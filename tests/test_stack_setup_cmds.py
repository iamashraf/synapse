"""stack.sh ensure-secrets and recreate: run against a temp ROOT and a fake podman that only records argv and env."""
import os
import re
import shutil
import stat
import subprocess
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
STACK = REPO / "scripts" / "stack.sh"


def make_root(tmp_path):
    root = tmp_path / "root"
    (root / "scripts").mkdir(parents=True)
    (root / "deploy").mkdir()
    shutil.copy(STACK, root / "scripts" / "stack.sh")
    shutil.copy(REPO / "deploy" / "compose.yaml", root / "deploy" / "compose.yaml")
    for name, target in ((".venv", REPO / ".venv"), ("synapse", REPO / "synapse"), ("scripts/audit_verify.py", REPO / "scripts" / "audit_verify.py")):
        (root / name).symlink_to(target)
    (root / "flows").mkdir()
    b = tmp_path / "bin"
    b.mkdir()
    log = tmp_path / "podman.log"
    (b / "podman").write_text(
        '#!/bin/sh\n[ "$1 $2" = "volume ls" ] && exit 0\n'
        f'echo "$*" >> "{log}"\n'
        f'echo "ENV POSTURE=[$SYNAPSE_TEST_POSTURE] RESET=[$TEST_RESET_TOKEN] TRACE=[$CONSOLE_TRACE_URL] DEMO=[$STACK_DEMO] MTLS=[$STACK_MTLS]" >> "{log}"\n')
    (b / "podman").chmod(0o755)
    env = {**os.environ, "PATH": f"{b}:{os.environ['PATH']}", "HOME": str(tmp_path)}
    for k in ("STACK_DEMO", "STACK_MTLS", "STUDIO_USE_ANT_LOGIN", "SYNAPSE_TEST_POSTURE", "TEST_RESET_TOKEN", "CONSOLE_TRACE_URL", "AUDIT_KEYS"):
        env.pop(k, None)
    return root, env, log


def run(root, env, *args, **extra):
    return subprocess.run(["sh", str(root / "scripts" / "stack.sh"), *args], capture_output=True, text=True, timeout=60, env={**env, **extra})


def secret_files(root):
    fs = [root / ".env", root / "results/stack/staff_token", root / "flows/.lock", root / ".secrets/demo/dob_pepper"]
    fs += [p for d in (".secrets/studio", ".secrets/knowledge") for p in (root / d).iterdir()]
    fs += list((root / ".secrets/audit").rglob("k0001.key"))
    return fs


def test_ensure_secrets_creates_everything_once_mode_600(tmp_path):
    root, env, log = make_root(tmp_path)
    r = run(root, env, "ensure-secrets")
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip().endswith("ensure-secrets ok")
    fs = secret_files(root)
    assert len([p for p in fs if p.name == "k0001.key"]) == 2
    assert {p.name for p in fs} >= {".env", "staff_token", "dob_pepper", ".lock", "token", "gateway_token", "read_token", "write_token"}
    for p in fs:
        assert stat.S_IMODE(p.stat().st_mode) == 0o600, p
    for d in (".secrets/studio", ".secrets/knowledge", ".secrets/demo"):
        assert stat.S_IMODE((root / d).stat().st_mode) == 0o700, d
    before = {p: p.read_bytes() for p in fs}
    r2 = run(root, env, "ensure-secrets")
    assert r2.returncode == 0, r2.stderr
    assert {p: p.read_bytes() for p in secret_files(root)} == before
    out = r.stdout + r.stderr + r2.stdout + r2.stderr
    for data in before.values():
        for tok in re.findall(r"[0-9A-Za-z+/=_-]{16,}", data.decode(errors="ignore")):
            assert tok not in out
    assert not log.exists()  # no compose, no container


def test_recreate_only_uses_up_no_deps_force_recreate(tmp_path):
    root, env, log = make_root(tmp_path)
    assert run(root, env, "recreate", "callstate").returncode == 0
    text = log.read_text()
    assert "up -d --no-deps --force-recreate callstate" in text
    assert not re.search(r"\b(down|stop|rm|prune|volume)\b", text.replace("--no-deps", ""))


def test_recreate_refuses_an_unknown_service_with_rc_2(tmp_path):
    root, env, log = make_root(tmp_path)
    r = run(root, env, "recreate", "callstate", "nope")
    assert r.returncode == 2 and "nope" in r.stderr
    assert not log.exists()


def test_recreate_studio_adds_the_profile(tmp_path):
    root, env, log = make_root(tmp_path)
    assert run(root, env, "recreate", "studio", "studio-assistant").returncode == 0
    assert "--profile studio-assistant up -d --no-deps --force-recreate studio studio-assistant" in log.read_text()


def test_recreate_accepts_console_and_observer(tmp_path):
    root, env, log = make_root(tmp_path)
    assert run(root, env, "recreate", "console", "observer").returncode == 0
    assert "--force-recreate console observer" in log.read_text()


def test_recreate_exports_the_up_posture_blanks_and_passes_overlay_env(tmp_path):
    root, env, log = make_root(tmp_path)
    r = run(root, env, "recreate", "console", SYNAPSE_TEST_POSTURE="1", TEST_RESET_TOKEN="leak", STACK_DEMO="1")
    assert r.returncode == 0, r.stderr
    assert "ENV POSTURE=[] RESET=[] TRACE=[http://127.0.0.1:3000] DEMO=[1]" in log.read_text()
    assert "compose.demo.yaml" in log.read_text()


def test_recreate_adds_langfuse_tls_only_with_stack_mtls(tmp_path):
    root, env, log = make_root(tmp_path)
    assert run(root, env, "recreate", "langfuse-web").returncode == 0
    assert "langfuse-tls" not in log.read_text()
    log.unlink()
    assert run(root, env, "recreate", "langfuse-web", STACK_MTLS="1").returncode == 0
    assert "--force-recreate langfuse-web langfuse-tls" in log.read_text()
    log.unlink()
    assert run(root, env, "recreate", "langfuse-tls", STACK_MTLS="1").returncode == 0
    assert "--force-recreate langfuse-tls" in log.read_text()


def test_dispatcher_and_usage_list_the_new_commands():
    t = STACK.read_text()
    assert re.search(r"^  ensure-secrets\) ", t, re.M) and re.search(r"^  recreate\) ", t, re.M)
    assert "ensure-secrets | recreate SERVICE" in t
