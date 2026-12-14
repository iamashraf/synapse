"""stack.sh ensure-secrets and recreate: run against a temp ROOT and a fake podman that only records argv and env."""
import os
import re
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.usefixtures("operator_shell")  # runs the operator scripts

REPO = Path(__file__).resolve().parents[1]
STACK = REPO / "scripts" / "stack.sh"


def make_root(tmp_path):
    root = tmp_path / "root"
    (root / "scripts").mkdir(parents=True)
    (root / "deploy").mkdir()
    shutil.copy(STACK, root / "scripts" / "stack.sh")
    for f in ("compose.yaml", "compose.mtls.yaml", "compose.demo.yaml", "compose.demo-mtls.yaml", "compose.studio-ant-login.yaml", "compose.console-tls.yaml"):
        shutil.copy(REPO / "deploy" / f, root / "deploy" / f)
    app_id = root / "scripts" / "app_src_id.sh"
    app_id.write_text("#!/bin/sh\necho src1\n")
    app_id.chmod(0o755)
    for name, target in ((".venv", Path(sys.prefix)), ("synapse", REPO / "synapse"), ("scripts/audit_verify.py", REPO / "scripts" / "audit_verify.py")):
        (root / name).symlink_to(target)
    (root / "flows").mkdir()
    b = tmp_path / "bin"
    b.mkdir()
    log = tmp_path / "podman.log"
    (b / "podman").write_text(
        '#!/bin/sh\n[ "$1 $2" = "volume ls" ] && exit 0\n'
        '[ "$1 $2" = "image inspect" ] && { echo "${FAKE_IMAGE_LABEL-src1}"; exit 0; }\n'
        f'echo "$*" >> "{log}"\n'
        f'echo "ENV POSTURE=[$SYNAPSE_TEST_POSTURE] RESET=[$TEST_RESET_TOKEN] TRACE=[$CONSOLE_TRACE_URL] DEMO=[$STACK_DEMO] MTLS=[$STACK_MTLS] ENROL=[$SYNAPSE_VOICE_ENROL]" >> "{log}"\n')
    (b / "podman").chmod(0o755)
    env = {**os.environ, "PATH": f"{b}:{os.environ['PATH']}", "HOME": str(tmp_path), "STACK_QUIC": "0"}  # QUIC off whatever the shell has; tests/test_quic.py covers it
    for k in ("STACK_DEMO", "STACK_MTLS", "STUDIO_USE_ANT_LOGIN", "SYNAPSE_TEST_POSTURE", "TEST_RESET_TOKEN", "CONSOLE_TRACE_URL", "AUDIT_KEYS", "FAKE_IMAGE_LABEL", "SYNAPSE_VOICE_ENROL"):
        env.pop(k, None)
    return root, env, log


def run(root, env, *args, **extra):
    return subprocess.run(["sh", str(root / "scripts" / "stack.sh"), *args], capture_output=True, text=True, timeout=60, env={**env, **extra})


def secret_files(root):
    fs = [root / ".env", root / "results/stack/staff_token", root / "flows/.lock", root / ".secrets/demo/dob_pepper"]
    fs += [p for d in (".secrets/studio", ".secrets/knowledge") for p in (root / d).iterdir() if p.is_file()]
    fs += list((root / ".secrets/audit").rglob("k0001.key"))
    return fs


def test_ensure_secrets_creates_everything_once_mode_600(tmp_path):
    root, env, log = make_root(tmp_path)
    r = run(root, env, "ensure-secrets")
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip().endswith("ensure-secrets ok")
    fs = secret_files(root)
    keys = {p.relative_to(root).as_posix() for p in fs if p.name == "k0001.key"}
    assert keys == {f".secrets/audit/{d}/k0001.key" for d in ("callstate", "memory", "studio", "tools")}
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
    assert not log.exists()


def test_the_tools_audit_key_is_made_only_under_stack_demo(tmp_path):
    root, env, _ = make_root(tmp_path)
    tools = root / ".secrets/audit/tools/k0001.key"
    assert run(root, env, "recreate", "callstate").returncode == 0
    assert not tools.exists()
    assert run(root, env, "recreate", "callstate", STACK_DEMO="1").returncode == 0
    assert stat.S_IMODE(tools.stat().st_mode) == 0o600
    before = tools.read_bytes()
    assert run(root, env, "recreate", "callstate", STACK_DEMO="1").returncode == 0
    assert tools.read_bytes() == before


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
    r = run(root, env, "recreate", "console", SYNAPSE_TEST_POSTURE="1", STACK_DEMO="1")
    assert r.returncode == 0, r.stderr
    assert "ENV POSTURE=[] RESET=[] TRACE=[http://127.0.0.1:3000] DEMO=[1]" in log.read_text()
    assert "compose.demo.yaml" in log.read_text()


def test_the_open_trace_link_is_https_under_stack_mtls_and_a_set_value_wins(tmp_path):
    """Langfuse is served over TLS (langfuse-tls) with STACK_MTLS=1: the browser follows the console's Open trace link, so its scheme must match."""
    root, env, log = make_root(tmp_path)
    assert run(root, env, "recreate", "console", STACK_MTLS="1").returncode == 0
    assert "TRACE=[https://127.0.0.1:3000]" in log.read_text()
    log.unlink()
    assert run(root, env, "recreate", "console", STACK_MTLS="1", CONSOLE_TRACE_URL="http://lf.example:3000").returncode == 0
    assert "TRACE=[http://lf.example:3000]" in log.read_text()
    log.unlink()
    assert run(root, env, "recreate", "console", STACK_MTLS="1", CONSOLE_TRACE_URL="").returncode == 0
    assert "TRACE=[]" in log.read_text()


def test_up_and_recreate_take_the_trace_link_default_from_one_place():
    t = STACK.read_text()
    assert len(re.findall(r"^\s*console_trace_url$", t, re.M)) == 2
    assert "CONSOLE_TRACE_URL-http://127.0.0.1:3000" not in t


def test_recreate_of_langfuse_web_refuses_under_stack_mtls_and_the_sidecar_alone_passes(tmp_path):
    root, env, _ = make_root(tmp_path)
    log = podman_like(tmp_path, ["synapse-langfuse-web-1"])
    assert run(root, env, "recreate", "langfuse-web").returncode == 0
    assert "langfuse-tls" not in log.read_text()
    log.unlink()
    r = run(root, env, "recreate", "langfuse-web", STACK_MTLS="1")
    assert r.returncode == 2 and "langfuse-tls shares langfuse-web's network namespace" in r.stderr
    assert "up -d" not in log.read_text()
    log.unlink()
    assert run(root, env, "recreate", "langfuse-tls", STACK_MTLS="1").returncode == 0
    assert "--force-recreate langfuse-tls" in log.read_text()


def test_dispatcher_and_usage_list_the_new_commands():
    t = STACK.read_text()
    assert re.search(r"^  ensure-secrets\) ", t, re.M) and re.search(r"^  recreate\) ", t, re.M)
    assert "ensure-secrets | secrets-check | recreate SERVICE" in t and re.search(r"^  secrets-check\) ", t, re.M)


def test_recreate_with_no_args_is_usage_rc_64(tmp_path):
    root, env, log = make_root(tmp_path)
    r = run(root, env, "recreate")
    assert r.returncode == 64 and "usage:" in r.stderr
    assert not log.exists()


def test_recreate_passes_the_ant_login_overlay_and_the_mtls_overlay_reaches_compose(tmp_path):
    root, env, log = make_root(tmp_path)
    assert run(root, env, "recreate", "console", STACK_DEMO="1", STUDIO_USE_ANT_LOGIN="1").returncode == 0
    assert "compose.studio-ant-login.yaml" in log.read_text()
    log.unlink()
    assert run(root, env, "recreate", "console", STACK_MTLS="1", STUDIO_USE_ANT_LOGIN="0").returncode == 0
    assert "-f " + str(root / "deploy/compose.mtls.yaml") in log.read_text()


def test_the_leak_scan_looks_at_whole_lines_not_just_values(tmp_path):
    root, env, _ = make_root(tmp_path)
    r = run(root, env, "ensure-secrets")
    secrets = [ln.split("=", 1)[1] for ln in (root / ".env").read_text().splitlines() if "=" in ln]
    assert secrets and all(len(v) >= 16 for v in secrets)
    assert not any(v in r.stdout + r.stderr or "=" + v in r.stdout + r.stderr for v in secrets)


def _yaml_services(path):
    import yaml
    return set(yaml.safe_load(path.read_text())["services"])


OVERLAY_FILES = (("compose.mtls.yaml", {"STACK_MTLS": "1"}), ("compose.demo.yaml", {"STACK_DEMO": "1"}),
                 ("compose.demo-mtls.yaml", {"STACK_DEMO": "1", "STACK_MTLS": "1"}))


def test_recreate_accepts_exactly_the_services_of_the_layered_compose_files(tmp_path):
    """An unknown name prints the accepted list: it must equal base + the layered overlays + the two proxies rotate may name."""
    root, env, _ = make_root(tmp_path)
    dep = REPO / "deploy"
    for extra in ({}, {"STACK_MTLS": "1"}, {"STACK_DEMO": "1"}, {"STACK_DEMO": "1", "STACK_MTLS": "1"}):
        want = _yaml_services(dep / "compose.yaml") | {"livekit-tls", "langfuse-tls"}
        if extra.get("STACK_MTLS"):
            want |= _yaml_services(dep / "compose.mtls.yaml")
        if extra.get("STACK_DEMO"):
            want |= _yaml_services(dep / "compose.demo.yaml")
        if len(extra) == 2:
            want |= _yaml_services(dep / "compose.demo-mtls.yaml")
        r = run(root, env, "recreate", "nope", **{"STACK_DEMO": "0", "STACK_MTLS": "0", **extra})  # 0 drops what the last call remembered
        assert r.returncode == 2
        assert set(re.search(r"accepted: (.*)", r.stderr).group(1).split()) == want, extra


def test_recreate_accepts_every_name_rotate_prints_including_customer_under_demo_mtls(tmp_path):
    from synapse.setup.rotate import CUSTOMER, PY_SERVICES
    root, env, log = make_root(tmp_path)
    names = PY_SERVICES.split() + [CUSTOMER]
    r = run(root, env, "recreate", *names, STACK_DEMO="1", STACK_MTLS="1")
    assert r.returncode == 0, r.stderr
    assert "up -d --no-deps --force-recreate" in log.read_text() and "customer" in log.read_text()
    log.unlink()
    assert run(root, env, "recreate", "customer", STACK_DEMO="0", STACK_MTLS="0").returncode == 2


def test_recreate_of_livekit_without_stack_mtls_has_no_sidecar_to_handle(tmp_path):
    root, env, _ = make_root(tmp_path)
    log = podman_like(tmp_path, ["synapse-livekit-1"])
    assert run(root, env, "recreate", "livekit").returncode == 0
    assert "livekit-tls" not in log.read_text()


def podman_like(tmp_path, names):
    """A fake podman that lists `names` for `ps -a` and fails a compose recreate the way podman does when a netns sharer exists."""
    log = tmp_path / "podman.log"
    (tmp_path / "bin" / "podman").write_text(
        '#!/bin/sh\n[ "$1 $2" = "volume ls" ] && exit 0\n'
        '[ "$1 $2" = "image inspect" ] && { echo src1; exit 0; }\n'
        f'echo "$*" >> "{log}"\n'
        f'[ "$1 $2" = "ps -a" ] && {{ printf "%s\\n" {" ".join(names)}; exit 0; }}\n'
        + ('echo "Error: container has dependent containers which must be removed before it" >&2; exit 125\n'
           if any(n.endswith("-tls-1") for n in names) else 'exit 0\n'))
    return log


def test_recreate_refuses_a_netns_parent_before_stopping_anything_even_without_the_overlay(tmp_path):
    """The live fault: livekit-tls exists (an earlier mTLS up) but the shell forgot STACK_MTLS. Podman would fail mid-recreate."""
    root, env, _ = make_root(tmp_path)
    log = podman_like(tmp_path, ["synapse-livekit-1", "synapse-livekit-tls-1", "synapse-langfuse-web-1", "synapse-langfuse-tls-1"])
    for svc, side in (("livekit", "livekit-tls"), ("langfuse-web", "langfuse-tls")):
        r = run(root, env, "recreate", "callstate", svc)
        assert r.returncode == 2 and f"{side} shares {svc}'s network namespace" in r.stderr, r.stderr
    calls = log.read_text().splitlines()
    assert calls and all(c == "ps -a --format {{.Names}}" for c in calls), calls
    assert not (root / ".secrets").exists()


CONSOLE_TLS = {"STACK_MTLS": "1", "STACK_CONSOLE_TLS": "1"}
RM_SIDECAR = "rm -f synapse-console-tls-1"


def console_podman(tmp_path, *, sidecar=True, fail="", parent="console", side="console-tls"):
    """A podman where the parent cannot be recreated while its sidecar exists, as the real one; `fail` names the compose up that breaks."""
    log, there = tmp_path / "podman.log", tmp_path / "sidecar"
    if sidecar:
        there.touch()
    (tmp_path / "bin" / "podman").write_text(f"""#!/bin/sh
[ "$1 $2" = "volume ls" ] && exit 0
[ "$1 $2" = "image inspect" ] && {{ echo "${{FAKE_IMAGE_LABEL-src1}}"; exit 0; }}
echo "$*" >> "{log}"
if [ "$1" = ps ]; then echo synapse-{parent}-1; echo synapse-langfuse-tls-1; [ -f "{there}" ] && echo synapse-{side}-1; exit 0; fi
[ "$*" = "rm -f synapse-{side}-1" ] && {{ [ "{fail}" = rm ] && exit 125; rm -f "{there}"; exit 0; }}
case "$*" in
  *"--force-recreate"*" {side}") [ "{fail}" = sidecar ] && exit 125; touch "{there}" ;;
  *"--force-recreate"*) [ "{fail}" = parent ] && exit 125; [ -f "{there}" ] && {{ echo "has dependent containers" >&2; exit 125; }} ;;
esac
exit 0
""")
    return log


LIVEKIT_RM = "rm -f synapse-livekit-tls-1"


@pytest.mark.parametrize("sidecar", [True, False])
@pytest.mark.parametrize("args", [("livekit",), ("callstate", "livekit", "livekit-tls")])
def test_recreate_of_livekit_under_mtls_removes_and_recreates_only_its_sidecar(tmp_path, sidecar, args):
    root, env, _ = make_root(tmp_path)
    log = console_podman(tmp_path, sidecar=sidecar, parent="livekit", side="livekit-tls")
    r = run(root, env, "recreate", *args, STACK_MTLS="1")
    assert r.returncode == 0, r.stderr
    parents = " ".join(a for a in args if a != "livekit-tls")
    assert changes(log) == [*([LIVEKIT_RM] if sidecar else []), parents, "livekit-tls"]


def test_a_failed_livekit_recreate_says_signalling_is_down_and_what_to_run(tmp_path):
    root, env, _ = make_root(tmp_path)
    log = console_podman(tmp_path, parent="livekit", side="livekit-tls", fail="sidecar")
    r = run(root, env, "recreate", "livekit", STACK_MTLS="1")
    assert r.returncode == 1 and "LiveKit signalling is down" in r.stderr and "stack.sh recreate livekit-tls" in r.stderr, r.stderr
    assert changes(log) == [LIVEKIT_RM, "livekit", "livekit-tls"]


def changes(log):
    """The podman calls that change something, compose calls cut to the services they name."""
    return [c.split("--force-recreate ")[1] if "--force-recreate" in c else c for c in log.read_text().splitlines() if not c.startswith("ps ")]


@pytest.mark.parametrize("sidecar", [True, False])
@pytest.mark.parametrize("args", [("console",), ("callstate", "console", "console-tls")])
def test_recreate_of_console_removes_and_recreates_only_its_sidecar(tmp_path, sidecar, args):
    root, env, _ = make_root(tmp_path)
    log = console_podman(tmp_path, sidecar=sidecar)
    r = run(root, env, "recreate", *args, **CONSOLE_TLS)
    assert r.returncode == 0, r.stderr
    parents = " ".join(a for a in args if a != "console-tls")
    assert changes(log) == [*([RM_SIDECAR] if sidecar else []), parents, "console-tls"]


def test_precheck_and_the_refusals_of_other_sidecars_remove_nothing(tmp_path):
    root, env, _ = make_root(tmp_path)
    log = console_podman(tmp_path)
    assert run(root, env, "precheck", "console", **CONSOLE_TLS).returncode == 0
    r = run(root, env, "recreate", "console", "langfuse-web", **CONSOLE_TLS)
    assert r.returncode == 2 and "langfuse-tls shares langfuse-web's network namespace" in r.stderr
    r = run(root, env, "recreate", "console", FAKE_IMAGE_LABEL="old", **CONSOLE_TLS)
    assert r.returncode == 1 and "stale synapse-app image" in r.stderr
    r = run(root, env, "recreate", "console", STACK_MTLS="1")
    assert r.returncode == 2 and "STACK_CONSOLE_TLS=1" in r.stderr
    assert changes(log) == []


@pytest.mark.parametrize("fail,message,done", [
    ("rm", "nothing was recreated", [RM_SIDECAR]),
    ("parent", "https://console.localhost:8943 is down. Fix the error above", [RM_SIDECAR, "console"]),
    ("sidecar", "Run: stack.sh recreate console-tls", [RM_SIDECAR, "console", "console-tls"])])
def test_a_failed_step_says_what_is_left(tmp_path, fail, message, done):
    root, env, _ = make_root(tmp_path)
    log = console_podman(tmp_path, fail=fail)
    r = run(root, env, "recreate", "console", **CONSOLE_TLS)
    assert r.returncode == 1 and message in r.stderr, r.stderr
    assert changes(log) == done


def test_console_tls_without_a_podman_list_fails_closed_only_under_its_flag(tmp_path):
    root, env, _ = make_root(tmp_path)
    podman_like(tmp_path, [])
    r = run(root, env, "precheck", "console", **CONSOLE_TLS)
    assert r.returncode == 2 and "whether console-tls" in r.stderr
    assert run(root, env, "precheck", "console").returncode == 0
    assert run(root, env, "precheck", "console-tls", STACK_MTLS="1").returncode == 2


def test_down_from_a_shell_without_the_flag_removes_the_console_sidecar_first(tmp_path):
    root, env, log = make_root(tmp_path)
    (root / ".env").write_text("LIVEKIT_API_KEY=x\n")
    run(root, env, "down", STACK_CONFIRM_DESTROY="1")
    calls = [c for c in log.read_text().splitlines() if not c.startswith("ENV ")]
    down = next(i for i, c in enumerate(calls) if c.startswith("compose ") and c.endswith(" down"))
    assert calls.index(RM_SIDECAR) < down


def test_recreate_warns_about_an_orphan_container_and_removes_nothing(tmp_path):
    root, env, _ = make_root(tmp_path)
    log = podman_like(tmp_path, ["synapse-livekit-1", "3f2a9c1b7d4e_synapse-livekit-1", "abc123_synapse-agent-2"])
    r = run(root, env, "recreate", "livekit")
    assert "warning: orphan container 3f2a9c1b7d4e_synapse-livekit-1" in r.stderr and "abc123" not in r.stderr
    r = run(root, env, "recreate", "agent")
    assert "warning: orphan container abc123_synapse-agent-2" in r.stderr
    assert not re.search(r"\b(stop|rm|kill)\b", log.read_text())


def test_the_netns_parser_matches_every_compose_file():
    import yaml

    class Loader(yaml.SafeLoader):
        pass
    Loader.add_constructor("!override", lambda ld, n: ld.construct_sequence(n) if isinstance(n, yaml.SequenceNode) else ld.construct_mapping(n))
    want = set()
    for f in sorted((REPO / "deploy").glob("compose*.yaml")):
        for name, svc in (yaml.load(f.read_text(), Loader=Loader).get("services") or {}).items():
            if str((svc or {}).get("network_mode", "")).startswith("service:"):
                want.add((svc["network_mode"].removeprefix("service:"), name))
    assert want == {("livekit", "livekit-tls"), ("langfuse-web", "langfuse-tls"), ("console", "console-tls"), ("grafana", "grafana-tls")}
    got = subprocess.run(["sh", "-c", f'ROOT="{REPO}"; eval "$(sed -n "/^netns_sharers()/,/^}}/p" "{STACK}")"; netns_sharers'],
                         capture_output=True, text=True, check=True).stdout
    assert {tuple(ln.split()) for ln in got.splitlines()} == want


def test_recreate_refuses_a_stale_app_image_for_the_app_services(tmp_path):
    root, env, log = make_root(tmp_path)
    for svc in ("callstate", "console", "memory", "agent"):
        r = run(root, env, "recreate", svc, FAKE_IMAGE_LABEL="old")
        assert r.returncode == 1 and "the stack is up on a stale synapse-app image (label old, code src1)" in r.stderr, svc
    assert not log.exists()
    assert run(root, env, "recreate", "langfuse-redis", FAKE_IMAGE_LABEL="old").returncode == 0
    assert run(root, env, "recreate", "callstate").returncode == 0


def test_recreate_rejects_an_empty_service_name_before_any_podman_call(tmp_path):
    root, env, log = make_root(tmp_path)
    for args in (("",), ("callstate", ""), ("  ",)):
        r = run(root, env, "recreate", *args)
        assert r.returncode == 2 and "empty service name; nothing done" in r.stderr, args
    assert not log.exists()


def test_recreate_fails_closed_when_podman_ps_gives_no_list(tmp_path):
    root, env, log = make_root(tmp_path)
    r = run(root, env, "recreate", "livekit")
    assert r.returncode == 2 and "podman ps -a gave no container list" in r.stderr and "livekit-tls" in r.stderr
    assert "up -d" not in log.read_text()
    (tmp_path / "bin" / "podman").write_text(f'#!/bin/sh\necho "$*" >> "{log}"\nexit 125\n')
    r = run(root, env, "recreate", "langfuse-web")
    assert r.returncode == 2 and "podman ps -a gave no container list" in r.stderr
    assert "up -d" not in log.read_text()
    assert run(root, env, "recreate", "langfuse-redis").returncode != 2


def test_precheck_runs_the_refusals_and_writes_nothing(tmp_path):
    root, env, _ = make_root(tmp_path)
    log = podman_like(tmp_path, ["synapse-livekit-1", "synapse-livekit-tls-1"])
    r = run(root, env, "precheck", "livekit", "callstate", "agent")
    assert r.returncode == 2 and "livekit-tls shares livekit's network namespace" in r.stderr
    r = run(root, env, "precheck", "callstate", "agent")
    assert r.returncode == 0 and "precheck ok" in r.stdout
    assert all(c == "ps -a --format {{.Names}}" for c in log.read_text().splitlines())
    assert not (root / ".secrets").exists()


def _rotate(root, name):
    from synapse.setup import cli
    from synapse.setup.ctx import real_runner
    from tests.setup_helpers import make_ctx
    ctx, _ = make_ctx(root, run=real_runner)
    return cli.main(["rotate", name, "--yes"], ctx), ctx.err.getvalue()


def _secret(root, rel, value):
    f = root / ".secrets" / rel
    f.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    f.write_text(value)
    f.chmod(0o600)
    return f


def test_rotate_of_a_netns_parent_refuses_before_writing_the_value(tmp_path, monkeypatch):
    root, env, _ = make_root(tmp_path)
    log = podman_like(tmp_path, ["synapse-livekit-1", "synapse-livekit-tls-1", "synapse-langfuse-web-1", "synapse-langfuse-tls-1"])
    monkeypatch.setenv("PATH", env["PATH"])
    monkeypatch.setenv("STACK_MTLS", "1")
    monkeypatch.setenv("STACK_QUIC", "0")
    for k in ("STACK_DEMO", "STUDIO_USE_ANT_LOGIN"):
        monkeypatch.delenv(k, raising=False)
    for name, rel, side in (("nextauth", "langfuse/nextauth_secret", "langfuse-tls"), ("redis-auth", "langfuse/redis_auth", "langfuse-tls")):
        f = _secret(root, rel, "old-value-NOT-A-SECRET\n")
        rc, err = _rotate(root, name)
        assert rc == 1 and f"{side} shares" in err and "nothing written, nothing restarted" in err, (name, err)
        assert f.read_text() == "old-value-NOT-A-SECRET\n", name
    assert not re.search(r"\b(up|stop|rm|restart|compose)\b", log.read_text())


@pytest.mark.parametrize("flag,sidecar,rotated", [("1", True, True), ("1", False, True), (None, True, False)])
def test_rotate_of_a_console_secret_goes_through_the_sidecar_handling(tmp_path, monkeypatch, flag, sidecar, rotated):
    root, env, _ = make_root(tmp_path)
    log = console_podman(tmp_path, sidecar=sidecar)
    monkeypatch.setenv("PATH", env["PATH"])
    monkeypatch.setenv("STACK_MTLS", "1")
    monkeypatch.setenv("STACK_QUIC", "0")
    for k in ("STACK_DEMO", "STUDIO_USE_ANT_LOGIN", "STACK_CONSOLE_TLS"):
        monkeypatch.delenv(k, raising=False)
    if flag:
        monkeypatch.setenv("STACK_CONSOLE_TLS", flag)
    f = _secret(root, "../results/stack/staff_token", "old-value-NOT-A-SECRET\n")
    rc, err = _rotate(root, "staff-token")
    done = [c for c in changes(log) if c == RM_SIDECAR or "console" in c and not c.startswith("compose ")]
    if rotated:
        assert rc == 0, err
        assert done == [*([RM_SIDECAR] if sidecar else []), "callstate console memory observer", "console-tls"]
        assert f.read_text() != "old-value-NOT-A-SECRET\n"
    else:
        assert rc != 0 and "STACK_CONSOLE_TLS=1" in err, err
        assert done == [] and f.read_text() == "old-value-NOT-A-SECRET\n"


def test_recreate_and_precheck_of_an_otel_service_need_the_owners_gate(tmp_path):
    """otel-collector, prometheus and grafana never start (or pass a precheck) while their manifest entries are unapproved."""
    root, env, log = make_root(tmp_path)
    shutil.copy(REPO / "scripts" / "verify_manifest.py", root / "scripts")
    m = tmp_path / "m.toml"
    m.write_text('[[image]]\nname="otel-collector"\nref="x@sha256:1"\napproved=false\n[[image]]\nname="prometheus"\nref="y@sha256:2"\napproved=false\n[[image]]\nname="grafana"\nref="g@sha256:3"\napproved=false\n')
    for args in (("precheck", "otel-collector"), ("recreate", "grafana"), ("recreate", "prometheus"), ("recreate", "callstate", "otel-collector")):
        r = run(root, env, *args, MANIFEST=str(m))
        assert r.returncode == 1 and "otel: telemetry needs otel-collector, prometheus and grafana approved" in r.stderr, (args, r.stderr)
    r = run(root, env, "precheck", "callstate", MANIFEST=str(m), STACK_OTEL="1")
    assert r.returncode == 1 and "otel: telemetry needs otel-collector, prometheus and grafana approved" in r.stderr
    assert "up -d" not in (log.read_text() if log.exists() else "")


def test_stack_otel_up_and_recreate_refuse_before_any_other_step(tmp_path):
    """STACK_OTEL=1 with the images unapproved: refused first, so no Whisper, no VM start, no secret and no podman call."""
    root, env, log = make_root(tmp_path)
    shutil.copy(REPO / "scripts" / "verify_manifest.py", root / "scripts")
    m = tmp_path / "m.toml"
    m.write_text('[[image]]\nname="otel-collector"\nref="x@sha256:1"\napproved=false\n[[image]]\nname="prometheus"\nref="y@sha256:2"\napproved=false\n[[image]]\nname="grafana"\nref="g@sha256:3"\napproved=false\n')
    for args in (("up",), ("recreate", "agent"), ("otel",)):
        r = run(root, env, *args, MANIFEST=str(m), STACK_OTEL="1")
        assert r.returncode == 1 and r.stderr.startswith("otel: telemetry needs"), (args, r.stderr)
    assert not log.exists() and not (root / ".env").exists() and not (root / "results").exists()


def test_status_lists_the_stt_relay_under_stack_mtls_only(tmp_path):
    root, env, _ = make_root(tmp_path)
    with_mtls = run(root, env, "status", STACK_MTLS="1").stdout
    assert any(line.split()[:1] == ["stt-relay"] for line in with_mtls.splitlines()), with_mtls
    assert "stt-relay" not in run(root, env, "status").stdout


def test_voice_enrol_set_on_a_recreate_reaches_compose_and_callstate_reads_it_from_there(tmp_path):
    root, env, log = make_root(tmp_path)
    assert run(root, env, "recreate", "callstate", SYNAPSE_VOICE_ENROL="1").returncode == 0
    assert "ENROL=[1]" in log.read_text()
    log.unlink()
    assert run(root, env, "recreate", "callstate").returncode == 0
    assert "ENROL=[]" in log.read_text()
    import yaml
    services = yaml.safe_load((REPO / "deploy" / "compose.yaml").read_text())["services"]
    assert services["callstate"]["environment"]["SYNAPSE_VOICE_ENROL"] == "${SYNAPSE_VOICE_ENROL:-}"
    assert [n for n, d in services.items() if "SYNAPSE_VOICE_ENROL" in str(d.get("environment", {}))] == ["callstate"]


def test_status_without_stack_mtls_says_why_a_live_whisper_does_not_answer(tmp_path):
    root, env, _ = make_root(tmp_path)
    for name, body in (("ps", "echo 'python -m synapse.tls.serve_stt'"), ("curl", "exit 1")):
        stub = tmp_path / "bin" / name
        stub.write_text(f"#!/bin/sh\n{body}\n")
        stub.chmod(0o755)
    (root / "results" / "stack").mkdir(parents=True)
    (root / "results" / "stack" / "stt.pid").write_text("123")
    r = run(root, env, "status")
    (line,) = [x for x in r.stdout.splitlines() if x.startswith("whisper")]
    assert r.returncode == 1 and "running unhealthy" in line and "STACK_MTLS=1" in line


def test_status_lists_console_customer_under_stack_demo_and_studio_only_when_present(tmp_path):
    root, env, _ = make_root(tmp_path)
    rows = lambda out: [x.split()[0] for x in out.splitlines() if x.strip()]  # noqa: E731
    plain = rows(run(root, env, "status").stdout)
    assert "console" in plain and "customer" not in plain
    assert "customer" in rows(run(root, env, "status", STACK_DEMO="1").stdout)
    assert {"studio", "studio-assistant"} <= set(plain)  # the stub answers every inspect: present
    stub = tmp_path / "bin" / "podman"
    stub.write_text('#!/bin/sh\ncase "$*" in *synapse-studio*) exit 1 ;; esac\nexit 0\n')
    r = run(root, env, "status")
    assert "studio" not in rows(r.stdout) and "studio-assistant" not in rows(r.stdout)
