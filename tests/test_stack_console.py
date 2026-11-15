"""Demo-1 console wiring: compose service, host-built web app, data volume, shared staff token."""
import os
import re
import stat
import subprocess
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
COMPOSE = ROOT / "deploy" / "compose.yaml"
STACK = ROOT / "scripts" / "stack.sh"
SECRET_ENV = "STAFF_TOKEN_FILE"  # the one name of the shared-secret file setting; rename here and in compose.yaml / stack.sh


def svc(name):
    return yaml.safe_load(COMPOSE.read_text())["services"][name]


def test_console_is_published_on_loopback_only_and_on_offline_only():
    d = svc("console")
    assert d["ports"] == ["127.0.0.1:8900:8900/tcp"]
    assert d["networks"] == ["offline"]  # callstate's network; never egress
    assert d["command"] == ["python", "-m", "synapse.console", "serve", "--port", "8900"]
    assert d["image"] == svc("callstate")["image"]


def test_console_is_hardened_like_the_other_services():
    d = svc("console")
    assert d["read_only"] is True and d["cap_drop"] == ["ALL"] and "/tmp" in d["tmpfs"]
    assert "no-new-privileges" in d["security_opt"] and d["restart"] == "unless-stopped"
    assert not d.get("privileged") and d.get("network_mode") is None and "user" not in d  # the image's USER is the non-root app
    assert "USER app" in (ROOT / "deploy" / "synapse.Dockerfile").read_text()
    assert not [v for v in d["volumes"] if "sock" in str(v)]
    assert "/api/health" in " ".join(d["healthcheck"]["test"])


def test_console_env_and_flows_mounts():
    d = svc("console")
    e = d["environment"]
    assert e["CONSOLE_CALLSTATE_URL"] == "http://callstate:8800"
    assert e["CONSOLE_DATA_DIR"] == "/data/console" and e["CONSOLE_WEB_DIR"] == "/app/web"
    assert e["CONSOLE_INSECURE_LOOPBACK_COOKIES"] == "1"
    assert "../flows:/app/flows" in d["volumes"]  # rw: the console is the only writer
    assert "../flows:/app/flows:ro" in svc("callstate")["volumes"]
    assert "../prompts:/app/prompts:ro" in d["volumes"]
    assert d["depends_on"]["callstate"] == {"condition": "service_healthy"}


def test_no_node_image_in_compose():
    text = COMPOSE.read_text().lower()
    assert not re.search(r"image:.*\bnode\b", text) and not re.search(r"image:.*\bnpm\b", text)


def test_web_dist_is_mounted_read_only_from_the_host_build():
    assert "../synapse/console/web/dist:/app/web:ro" in svc("console")["volumes"]
    ig = (ROOT / ".gitignore").read_text().splitlines()
    assert "synapse/console/web/dist/" in ig and "synapse/console/web/node_modules/" in ig
    s = STACK.read_text()
    assert "npm ci --ignore-scripts" in s and "npm run build" in s and "build_console_web" in s


def run_build_step(tmp_path, dist="missing", node=True):
    # runs only build_console_web from stack.sh against a fake web folder and a fake npm that logs its calls
    web = tmp_path / "web"
    (web / "src").mkdir(parents=True)
    (web / "src" / "a.ts").write_text("x")
    (web / "package-lock.json").write_text("{}")
    if dist != "missing":
        (web / "dist").mkdir()
        old, new = (1, 1), (2_000_000_000, 2_000_000_000)
        os.utime(web / "dist", new if dist == "fresh" else old)
        os.utime(web / "src" / "a.ts", old if dist == "fresh" else new)
        os.utime(web / "package-lock.json", old)
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    if node:
        for n in ("node", "npm"):
            (bin_ / n).write_text(f'#!/bin/sh\necho "{n} $*" >> "{tmp_path}/calls"\n')
            (bin_ / n).chmod(0o755)
    text = STACK.read_text()
    start = text.index("build_console_web() {")
    fn = text[start:text.index("\n}\n", start) + 3]
    path = f"{bin_}:/usr/bin:/bin" if node else "/usr/bin:/bin"
    r = subprocess.run(["/bin/sh", "-c", f'WEB="{web}"\n{fn}\nbuild_console_web\n'], capture_output=True, text=True, timeout=30, env={"PATH": path})
    calls = (tmp_path / "calls").read_text() if (tmp_path / "calls").exists() else ""
    return r, calls


def test_build_step_runs_when_dist_is_missing_or_stale_and_skips_when_fresh(tmp_path):
    for d, built in (("missing", True), ("stale", True), ("fresh", False)):
        r, calls = run_build_step(tmp_path / d, dist=d)
        assert r.returncode == 0, r.stderr
        assert ("npm ci --ignore-scripts" in calls and "npm run build" in calls) is built, d


def test_build_step_fails_clearly_without_node(tmp_path):
    r, _ = run_build_step(tmp_path, node=False)
    assert r.returncode != 0 and "node" in r.stderr and "npm" in r.stderr


def test_console_data_is_a_named_volume():
    d = svc("console")
    assert "console_data:/data/console" in d["volumes"]
    assert "console_data" in yaml.safe_load(COMPOSE.read_text())["volumes"]


def test_staff_token_is_mounted_read_only_in_both_and_never_in_compose_text():
    doc = yaml.safe_load(COMPOSE.read_text())
    for s in ("console", "callstate", "memory"):  # memory: DELETE /customers/{id}/memory checks it
        d = doc["services"][s]
        assert d["environment"][SECRET_ENV] == "/run/secrets/staff_token", s
        assert "staff_token" in d["secrets"], s
    src = doc["secrets"]["staff_token"]["file"]
    assert src == "../results/stack/staff_token"  # results/ is git-ignored
    assert "results/" in (ROOT / ".gitignore").read_text().splitlines()
    # no secret value: only variable names and paths mention the token
    assert not re.search(r"staff_token\s*[:=]\s*[0-9a-f]{16,}", COMPOSE.read_text())


def run_token_step(tmp_path, pre=None):
    text = STACK.read_text()
    fn = text[text.index("ensure_staff_token() {"):text.index("\n}\n", text.index("ensure_staff_token() {")) + 3]
    f = tmp_path / "staff_token"
    if pre is not None:
        f.write_text(pre)
        f.chmod(0o644)
    r = subprocess.run(["/bin/sh", "-c", f'OUT="{tmp_path}"\n{fn}\nensure_staff_token\n'], capture_output=True, text=True,
                       env={"PATH": os.environ["PATH"]})
    return r, f


def test_token_is_created_mode_600_long_and_never_printed(tmp_path):
    r, f = run_token_step(tmp_path)
    assert r.returncode == 0, r.stderr
    v = f.read_text().strip()
    assert len(v) >= 48 and stat.S_IMODE(f.stat().st_mode) == 0o600
    assert v not in r.stdout and v not in r.stderr


def test_token_is_never_overwritten(tmp_path):
    r, f = run_token_step(tmp_path, pre="keep-this-fake-token-" + "x" * 40 + "\n")
    assert r.returncode == 0 and f.read_text().startswith("keep-this-fake-token-")
    assert stat.S_IMODE(f.stat().st_mode) == 0o600  # a loose mode is tightened, content untouched


def test_first_admin_line_is_printed_by_ready():
    assert "python -m synapse.console users add" in STACK.read_text()


def test_console_listens_on_all_interfaces_inside_but_is_published_on_loopback_only():
    d = svc("console")
    assert d["environment"]["CONSOLE_LISTEN_HOST"] == "0.0.0.0"  # inside the container; a loopback-only bind is unreachable through a published port
    assert all(p.startswith("127.0.0.1:") for p in d["ports"])


def fn_of(name):
    text = STACK.read_text()
    start = text.index(f"{name}() {{")
    return text[start:text.index("\n}\n", start) + 3]


def test_ready_prints_exactly_one_console_line_with_the_exact_address():
    r = subprocess.run(["/bin/sh", "-c", f"service_line() {{ echo down; }}\n{fn_of('ready')}\nready\n"], capture_output=True, text=True,
                       env={"PATH": os.environ["PATH"]})
    lines = [ln for ln in r.stdout.splitlines() if ln.startswith("Console")]
    assert lines == ["Console: http://127.0.0.1:8900 (open this exact address)"]


def run_cookie_check(tmp_path, compose_text):
    (tmp_path / "deploy").mkdir(exist_ok=True)
    (tmp_path / "deploy" / "compose.yaml").write_text(compose_text)
    return subprocess.run(["/bin/sh", "-c", f'ROOT="{tmp_path}"\n{fn_of("check_console_cookies")}\ncheck_console_cookies\n'],
                          capture_output=True, text=True, env={"PATH": os.environ["PATH"]})


def test_up_refuses_when_the_console_cookie_setting_is_not_one(tmp_path):
    ok = run_cookie_check(tmp_path, '      CONSOLE_INSECURE_LOOPBACK_COOKIES: "1"\n')
    assert ok.returncode == 0, ok.stderr
    for bad in ('      CONSOLE_INSECURE_LOOPBACK_COOKIES: "0"\n', "      OTHER: x\n"):
        r = run_cookie_check(tmp_path, bad)
        assert r.returncode != 0 and "CONSOLE_INSECURE_LOOPBACK_COOKIES" in r.stderr


def test_up_calls_the_cookie_check_before_starting_anything():
    up = fn_of("up")
    assert up.index("check_console_cookies") < up.index("ensure_env")


def test_flows_lock_file_is_created_mode_600_by_up_and_git_ignored(tmp_path):
    (tmp_path / "flows").mkdir()
    cmd = f'ROOT="{tmp_path}"\n{fn_of("ensure_flows_lock")}\nensure_flows_lock\nensure_flows_lock\n'
    r = subprocess.run(["/bin/sh", "-c", cmd], capture_output=True, text=True, env={"PATH": os.environ["PATH"]})
    f = tmp_path / "flows" / ".lock"
    assert r.returncode == 0, r.stderr
    assert f.exists() and stat.S_IMODE(f.stat().st_mode) == 0o600
    assert "ensure_flows_lock" in fn_of("up")
    assert "flows/.lock" in (ROOT / ".gitignore").read_text().split()


def test_first_admin_line_is_a_command_that_works_from_the_repo_root():
    # `podman compose -f deploy/compose.yaml exec` fails without --env-file (the compose file needs .env); a plain exec needs no compose file
    line = next(l for l in STACK.read_text().splitlines() if "First admin:" in l)
    assert "podman exec -it synapse-console-1 python -m synapse.console users add NAME --role admin" in line
    assert "podman compose" not in line
