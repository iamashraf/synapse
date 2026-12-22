import re
import stat
from datetime import datetime, timedelta, timezone
import sys
from pathlib import Path

import pytest

from synapse.pki.leafhours import read_leaf_hours
from synapse.pki.local_ca import LocalCA
from synapse.setup import cli
from synapse.setup.ctx import RunResult, real_runner
from synapse.setup.registry import REGISTRY, by_name
from synapse.setup.rotate import new_value, refusal_text
from tests.setup_helpers import FakeRunner, assert_no_leak, make_ctx, seed_secrets

REPO = Path(__file__).resolve().parents[1]
ROLL_SAFE = [c.name for c in REGISTRY if c.safety in ("roll-safe", "add-only")]
FILE_ENV = [c.name for c in REGISTRY if c.kind in ("file", "env") and c.safety == "roll-safe"]


class EnvRunner(FakeRunner):
    def __init__(self, answers=None):
        super().__init__(answers)
        self.envs: list = []

    def __call__(self, argv, *, env=None, tty=False):
        self.envs.append(env)
        return super().__call__(argv, env=env, tty=tty)


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for k in ("STACK_DEMO", "STACK_MTLS", "STUDIO_USE_ANT_LOGIN", "SYNAPSE_MODEL_PROFILE"):
        monkeypatch.delenv(k, raising=False)


def world(tmp_path, answers=None):
    runner = EnvRunner(answers)
    ctx, paths = make_ctx(tmp_path, run=runner)
    return ctx, paths, runner, seed_secrets(paths)


def go(ctx, *argv):
    return cli.main(["rotate", *argv], ctx)


def text(ctx):
    return ctx.out.getvalue() + ctx.err.getvalue()


def tree(root):
    return {str(p): (stat.S_IMODE(p.stat().st_mode), p.read_bytes()) for p in root.rglob("*") if p.is_file()}


def with_ca(paths, nxt):
    now = datetime(2026, 11, 22, tzinfo=timezone.utc)
    ca = LocalCA.create(paths.pki_dir / "ca", now)
    if nxt:
        ca.prepare_next(now)


def calls(runner):
    return [" ".join(c) for c in runner.calls]


@pytest.mark.parametrize("name", ROLL_SAFE)
def test_rotate_without_yes_changes_nothing(tmp_path, name):
    ctx, paths, runner, values = world(tmp_path)
    with_ca(paths, True)
    before = tree(tmp_path)
    assert go(ctx, name) == 3
    assert tree(tmp_path) == before and runner.calls == []
    assert_no_leak(text(ctx), values)


def test_rotate_staff_token_writes_new_value_mode_600_and_recreates_consumers(tmp_path):
    ctx, paths, runner, values = world(tmp_path)
    f = paths.root / "results/stack/staff_token"
    old = f.read_text()
    assert go(ctx, "staff-token", "--yes") == 0, text(ctx)
    new = f.read_text()
    assert new != old and re.fullmatch(r"[0-9a-f]{48}\n", new) and stat.S_IMODE(f.stat().st_mode) == 0o600
    c = calls(runner)
    ens = next(i for i, x in enumerate(c) if x.endswith("stack.sh ensure-secrets"))
    rec = next(i for i, x in enumerate(c) if x.endswith("stack.sh recreate callstate console memory observer"))
    assert ens < rec
    assert_no_leak(text(ctx), values | {new.strip()})


def test_rotate_file_class_replaces_only_that_file(tmp_path):
    ctx, paths, runner, values = world(tmp_path)
    f = paths.root / ".secrets/langfuse/redis_auth"
    env_before = paths.env_file.read_bytes()
    others = {p: p.read_bytes() for p in (paths.root / ".secrets").rglob("*") if p.is_file() and p != f}
    assert go(ctx, "redis-auth", "--yes") == 0
    assert re.fullmatch(r"[0-9a-f]{48}\n", f.read_text()) and stat.S_IMODE(f.stat().st_mode) == 0o600
    assert paths.env_file.read_bytes() == env_before
    assert {p: p.read_bytes() for p in others} == others
    assert "stack.sh recreate langfuse-redis langfuse-web langfuse-worker" in " ".join(calls(runner))


def test_rotate_viewer_password_writes_its_file_and_says_to_reseed(tmp_path):
    ctx, paths, _, _ = world(tmp_path)
    f = paths.root / ".secrets/langfuse/viewer_password"
    assert go(ctx, "viewer-password", "--yes") == 0
    assert re.fullmatch(r"[0-9a-f]{48}\n", f.read_text())
    assert "run STACK_MTLS=1 scripts/stack.sh up (with the stack's overlays) to re-seed the viewer login" in text(ctx)


def test_rotate_livekit_replaces_the_secret_file_and_the_key_id_line_with_the_right_formats(tmp_path):
    ctx, paths, _, _ = world(tmp_path)
    env_before = paths.env_file.read_text()
    assert go(ctx, "livekit", "--yes") == 0
    assert re.fullmatch(r"[0-9a-f]{64}\n", (paths.root / ".secrets/livekit/api_secret").read_text())
    assert paths.env_file.read_text() == env_before
    assert go(ctx, "livekit-key-id", "--yes") == 0
    kv = dict(line.split("=", 1) for line in paths.env_file.read_text().splitlines())
    assert re.fullmatch(r"API[0-9a-f]{16}", kv["LIVEKIT_API_KEY"])
    assert re.fullmatch(r"API[0-9a-f]{16}", new_value(by_name("livekit-key-id"), "LIVEKIT_API_KEY"))


def test_a_failed_recreate_exits_1_with_the_retry_command(tmp_path, monkeypatch):
    monkeypatch.setenv("STACK_DEMO", "1")
    ctx, _, runner, _ = world(tmp_path, lambda a: RunResult(1, "boom") if "recreate" in a else RunResult(0, ""))
    assert go(ctx, "staff-token", "--yes") == 1
    assert "value written; finish with: STACK_DEMO=1 scripts/stack.sh recreate callstate console memory observer" in ctx.err.getvalue()


def test_rotate_without_podman_reports_and_exits_0(tmp_path):
    def answers(a):
        if a[0] == "podman":
            raise FileNotFoundError(2, "No such file or directory")
        return RunResult(0, "")

    ctx, _, runner, _ = world(tmp_path, answers)
    assert go(ctx, "staff-token", "--yes") == 0
    assert "were not recreated" in ctx.out.getvalue() and "next up" in ctx.out.getvalue()
    assert not any("recreate" in x for x in calls(runner))


def test_rotate_passes_overlay_env_and_prints_it_in_plan_and_retry_line(tmp_path, monkeypatch):
    monkeypatch.setenv("STACK_DEMO", "1")
    monkeypatch.setenv("STACK_MTLS", "1")
    ctx, _, runner, _ = world(tmp_path, lambda a: RunResult(1, "") if "recreate" in a else RunResult(0, ""))
    assert go(ctx, "staff-token") == 3
    assert "STACK_DEMO=1 STACK_MTLS=1" in ctx.out.getvalue()
    assert go(ctx, "staff-token", "--yes") == 1
    assert "STACK_DEMO=1 STACK_MTLS=1 scripts/stack.sh recreate" in ctx.err.getvalue()
    rec = [e for a, e in zip(runner.calls, runner.envs) if "recreate" in a][0]
    assert rec["STACK_DEMO"] == "1" and rec["STACK_MTLS"] == "1"


@pytest.mark.parametrize("name", ["leaf", "ca"])
@pytest.mark.parametrize("mtls", [False, True])
def test_restart_langfuse_runs_only_with_stack_mtls(tmp_path, monkeypatch, name, mtls):
    if mtls:
        monkeypatch.setenv("STACK_MTLS", "1")
    ctx, paths, runner, _ = world(tmp_path)
    with_ca(paths, True)
    assert go(ctx, name, "--yes") == 0, text(ctx)
    assert any("restart_langfuse.sh" in x for x in calls(runner)) is mtls
    if not mtls:
        assert "no mTLS stack detected" in ctx.out.getvalue()


@pytest.mark.parametrize("name", [c.name for c in REGISTRY if c.safety in ("data-tied", "external")])
def test_every_data_tied_class_refuses_with_rc_3_even_with_yes(tmp_path, name):
    ctx, paths, runner, values = world(tmp_path)
    before = tree(tmp_path)
    assert go(ctx, name, "--yes") == 3
    assert tree(tmp_path) == before and runner.calls == []
    assert refusal_text(by_name(name)) in ctx.err.getvalue()
    if by_name(name).safety == "data-tied":
        assert "cannot" in ctx.err.getvalue()
    assert_no_leak(text(ctx), values)


class Hybrid(EnvRunner):
    """Real audit_verify.py, everything else faked."""

    def __call__(self, argv, *, env=None, tty=False):
        if any(a.endswith("audit_verify.py") for a in argv):
            self.calls.append(list(argv))
            return real_runner(argv, env=env)
        return super().__call__(argv, env=env, tty=tty)


def test_audit_rotate_adds_a_key_and_keeps_the_old_kid(tmp_path):
    (tmp_path / ".venv").symlink_to(Path(sys.prefix))
    (tmp_path / "scripts").symlink_to(REPO / "scripts")
    ctx, paths = make_ctx(tmp_path, run=Hybrid())
    kdir = paths.secrets_dir / "audit/callstate"
    first = real_runner([sys.executable, str(REPO / "scripts/audit_verify.py"), "keygen", "--key-dir", str(kdir)])
    assert first.stdout.strip() == "k0001"
    old = (kdir / "k0001.key").read_bytes()
    assert go(ctx, "audit-callstate") == 3 and sorted(p.name for p in kdir.iterdir()) == ["k0001.key"]
    assert go(ctx, "audit-callstate", "--yes") == 0, text(ctx)
    assert sorted(p.name for p in kdir.iterdir()) == ["k0001.key", "k0002.key"]
    assert (kdir / "k0001.key").read_bytes() == old
    assert "k0002" in ctx.out.getvalue() and "stack.sh recreate callstate" in " ".join(calls(ctx.run))


def test_rotate_leaf_forces_renew_then_restarts_langfuse_and_honours_leaf_hours(tmp_path, monkeypatch):
    monkeypatch.setenv("STACK_MTLS", "1")
    ctx, paths, runner, _ = world(tmp_path)
    assert go(ctx, "leaf", "--yes", "--leaf-hours", "168") == 0
    assert read_leaf_hours(paths.pki_dir) == "168"
    c = calls(runner)
    renew = next(i for i, x in enumerate(c) if x.endswith("pki.py renew --force"))
    assert c[renew + 1].endswith("restart_langfuse.sh")
    assert runner.envs[renew]["SYNAPSE_PKI_DIR"] == str(paths.pki_dir)
    assert "Whisper" in ctx.out.getvalue()
    assert go(ctx, "leaf", "--yes", "--leaf-hours", "5") == 2


def test_rotate_ca_calls_switch_issuer_then_says_retrust(tmp_path):
    ctx, paths, runner, _ = world(tmp_path)
    with_ca(paths, True)
    assert go(ctx, "ca", "--yes") == 0
    assert any(x.endswith("pki.py renew --switch-issuer") for x in calls(runner))
    assert "trust-ca" in ctx.out.getvalue().strip().splitlines()[-1]


def test_rotate_ca_refuses_with_the_window_date_when_no_next_ca(tmp_path):
    ctx, paths, runner, _ = world(tmp_path)
    with_ca(paths, False)
    assert go(ctx, "ca", "--yes") == 3
    ca = LocalCA.load(paths.pki_dir / "ca")
    assert f"no next CA yet: the roll window opens {ca.not_after - timedelta(days=30):%Y-%m-%d}" in ctx.err.getvalue()
    assert runner.calls == []


def test_rotate_unknown_class_is_rc_2_and_lists_names(tmp_path, capsys):
    ctx, _, _, _ = world(tmp_path)
    assert go(ctx, "bogus") == 2
    assert "staff-token" in capsys.readouterr().err


def test_rotate_list(tmp_path):
    ctx, _, runner, _ = world(tmp_path)
    assert go(ctx, "--list") == 0
    out = ctx.out.getvalue()
    assert re.search(r"^staff-token  roll-safe  callstate,console,memory,observer$", out, re.M)
    assert re.search(r"^dob-pepper  data-tied", out, re.M) and len(out.splitlines()) == len(REGISTRY)
    assert runner.calls == []


@pytest.mark.parametrize("yes", [[], ["--yes"]])
@pytest.mark.parametrize("name", [c.name for c in REGISTRY])
def test_rotate_never_prints_a_secret_value(tmp_path, name, yes):
    ctx, paths, _, values = world(tmp_path)
    with_ca(paths, True)
    go(ctx, name, *yes)
    assert_no_leak(text(ctx), values)
    if yes and by_name(name).kind == "env":
        assert_no_leak(text(ctx), set(re.findall(r"=((?:API)?[0-9a-f]{16,})", paths.env_file.read_text())))
    if yes and by_name(name).kind == "file" and (f := paths.root / by_name(name).location).read_text().strip() not in values:
        assert_no_leak(text(ctx), {f.read_text().strip()})


BASE = "callstate console memory knowledge observer tts livekit-tls studio studio-assistant agent".split()


@pytest.mark.parametrize("name", ["leaf", "ca"])
@pytest.mark.parametrize("demo,mtls", [(False, False), (False, True), (True, False), (True, True)])
def test_leaf_and_ca_print_the_reload_window_and_the_fallback(tmp_path, monkeypatch, name, demo, mtls):
    for k, on in (("STACK_DEMO", demo), ("STACK_MTLS", mtls)):
        if on:
            monkeypatch.setenv(k, "1")
    ctx, paths, _, _ = world(tmp_path)
    with_ca(paths, True)
    assert go(ctx, name, "--yes") == 0
    out = ctx.out.getvalue()
    assert "within 30 seconds" in out and "synapse doctor" in out and "services.certs" in out
    assert "Whisper" in out and "unverified" not in out
    fb = [ln for ln in out.splitlines() if "scripts/stack.sh recreate" in ln and ln.startswith("if a service still serves")]
    assert len(fb) == 1
    names = fb[0].split("recreate")[1].split()
    customer = name == "ca" and demo and mtls
    assert names == BASE + (["customer"] if customer else [])
    assert (("STACK_DEMO=1" in fb[0]) is demo) and (("STACK_MTLS=1" in fb[0]) is mtls)
    assert ("customer needs a recreate only under the demo overlay" in out) is (name == "ca")
    # the collector's client CA reload is not known to work, so a CA roll recreates it with the telemetry overlay on
    otel = [ln for ln in out.splitlines() if ln.endswith("scripts/stack.sh recreate otel-collector")]
    assert len(otel) == (name == "ca" and mtls)
    if otel:
        assert otel[0].startswith("STACK_OTEL=1 ") and ("STACK_DEMO=1" in otel[0]) is demo and "STACK_MTLS=1" in otel[0]


def test_the_fallback_services_are_exactly_the_compose_services_that_mount_pki_material():
    import yaml
    from synapse.setup.rotate import CUSTOMER, PY_SERVICES

    mounting, every = set(), set()
    for f in ("compose.mtls.yaml", "compose.demo-mtls.yaml"):
        for n, svc in yaml.safe_load((REPO / "deploy" / f).read_text())["services"].items():
            every.add(n)
            # Langfuse's stores and callstate-postgres pick up new leaves through restart_langfuse.sh (the renewer's hook), not a recreate.
            # grafana-tls reloads its leaf in place (environment *tls, 30 s), like the other proxies, and has no restart hook, so no recreate either.
            # otel-collector reloads its client leaf in place too (reload_interval: 30s, deploy/otel/collector.yaml); it is not in PY_SERVICES,
            # since every fallback line would then name it and stack.sh's otel gate would trip; a CA roll prints its own recreate line
            if any("/live/" in str(v) for v in svc.get("volumes", [])) and not n.startswith("langfuse-") and n not in ("callstate-postgres", "grafana-tls", "otel-collector"):
                mounting.add(n)
    listed = set(PY_SERVICES.split()) | {CUSTOMER}
    assert mounting == listed
    assert listed <= every


def test_a_failed_ensure_secrets_prints_the_ensure_secrets_retry(tmp_path, monkeypatch):
    monkeypatch.setenv("STACK_DEMO", "1")
    ctx, _, runner, _ = world(tmp_path, lambda a: RunResult(1, "no") if "ensure-secrets" in a else RunResult(0, ""))
    assert go(ctx, "staff-token", "--yes") == 1
    err = ctx.err.getvalue()
    assert "finish with: STACK_DEMO=1 scripts/stack.sh ensure-secrets" in err and "scripts/stack.sh recreate" not in err
    assert not any("recreate" in x for x in calls(runner))


@pytest.mark.parametrize("args,step", [(("leaf",), "pki.py renew --force"), (("audit-callstate",), "audit_verify.py keygen")])
def test_a_missing_python_or_script_is_one_line_not_a_traceback(tmp_path, args, step):
    def answers(a):
        if a[0].endswith("python"):
            raise FileNotFoundError(2, "No such file or directory")
        return RunResult(0, "")

    ctx, _, _, _ = world(tmp_path, answers)
    assert go(ctx, *args, "--yes") == 1
    assert step in ctx.err.getvalue() and "Traceback" not in text(ctx)


def ps(*names):
    return lambda a: RunResult(0, "\n".join(names) + "\n") if a[:2] == ["podman", "ps"] else RunResult(0, "")


@pytest.mark.parametrize("name", ["staff-token", "livekit", "leaf", "ca"])
@pytest.mark.parametrize("running,prefix", [
    (("synapse-langfuse-tls-1",), "STACK_MTLS=1"),
    (("synapse-demo-crm-1",), "STACK_DEMO=1"),
    (("synapse-demo-crm-1", "synapse-langfuse-tls-1"), "STACK_DEMO=1 STACK_MTLS=1"),
])
def test_rotate_refuses_when_a_running_stack_has_an_overlay_the_shell_lacks(tmp_path, name, running, prefix):
    ctx, paths, runner, values = world(tmp_path, ps("synapse-callstate-1", *running))
    with_ca(paths, True)
    before = tree(tmp_path)
    assert go(ctx, name, "--yes") == 3
    assert tree(tmp_path) == before
    assert f"Re-run: {prefix} scripts/synapse rotate {name} --yes" in ctx.err.getvalue() and "nothing was changed" in ctx.err.getvalue()
    assert not any(x.endswith(("pki.py renew --force", "pki.py renew --switch-issuer")) or "recreate" in x or "ensure-secrets" in x for x in calls(runner))
    assert_no_leak(text(ctx), values)


def test_rotate_proceeds_when_the_shell_overlay_matches_the_running_stack(tmp_path, monkeypatch):
    monkeypatch.setenv("STACK_MTLS", "1")
    monkeypatch.setenv("STACK_DEMO", "1")
    ctx, _, runner, _ = world(tmp_path, ps("synapse-demo-crm-1", "synapse-langfuse-tls-1"))
    assert go(ctx, "staff-token", "--yes") == 0, text(ctx)
    assert any("recreate" in x for x in calls(runner))


def test_rotate_leaf_proceeds_without_podman_and_the_plan_never_asks_podman(tmp_path):
    def gone(a):
        if a[0] == "podman":
            raise FileNotFoundError(2, "No such file or directory")
        return RunResult(0, "")

    ctx, _, runner, _ = world(tmp_path, gone)
    assert go(ctx, "leaf") == 3 and runner.calls == []
    assert go(ctx, "leaf", "--yes") == 0, text(ctx)


def test_rotate_ca_tells_the_user_to_recreate_the_agent_right_after_the_switch(tmp_path, monkeypatch):
    ctx, paths, _, _ = world(tmp_path)
    with_ca(paths, True)
    assert go(ctx, "ca", "--yes") == 0
    out = ctx.out.getvalue()
    assert "scripts/stack.sh recreate agent\n" in out and "customer needs a recreate only under" in out
    assert "right now" in out and "before the old CA retires" not in out
    assert "keep accepting client certificates from the old CA until they restart" in out
    monkeypatch.setenv("STACK_DEMO", "1")
    monkeypatch.setenv("STACK_MTLS", "1")
    ctx, paths, _, _ = world(tmp_path / "b")
    with_ca(paths, True)
    assert go(ctx, "ca", "--yes") == 0
    assert "\nSTACK_DEMO=1 STACK_MTLS=1 scripts/stack.sh recreate agent customer\n" in ctx.out.getvalue()


def test_rotate_ca_with_the_window_open_and_no_next_ca_says_to_prepare_it(tmp_path, monkeypatch):
    ctx, paths, runner, _ = world(tmp_path)
    with_ca(paths, False)
    ctx.now = lambda: datetime(2027, 1, 31, tzinfo=timezone.utc)
    assert go(ctx, "ca", "--yes") == 3
    err = ctx.err.getvalue()
    assert "scripts/synapse rotate leaf --yes" in err and "pki.py renew" in err and "window opens" not in err
    assert runner.calls == []


def test_pki_py_no_longer_says_the_next_ca_takes_over_at_a_cold_up():
    src = (REPO / "scripts/pki.py").read_text()
    assert "cold stack up" not in src and "run `synapse rotate ca` to make it the issuer" in src


def test_a_rotate_that_creates_a_missing_secret_prints_it(tmp_path):
    def answers(a):
        if a[-1] == "ensure-secrets":
            f = paths.root / ".secrets/knowledge/write_token"
            f.write_text("made\n")
            f.chmod(0o600)
        return RunResult(0, "")

    ctx, paths, _, values = world(tmp_path, answers)
    (paths.root / ".secrets/knowledge/write_token").unlink()
    assert go(ctx, "staff-token", "--yes") == 0
    assert "created: knowledge-write\n" in ctx.out.getvalue()
    assert_no_leak(text(ctx), values | {"made"})


def test_leaf_hours_flag_beats_an_exported_env_value_in_the_renew_child(tmp_path, monkeypatch):
    monkeypatch.setenv("SYNAPSE_PKI_LEAF_HOURS", "48")
    ctx, _, runner, _ = world(tmp_path)
    assert go(ctx, "leaf", "--yes", "--leaf-hours", "168") == 0
    renew = next(i for i, x in enumerate(calls(runner)) if x.endswith("pki.py renew --force"))
    assert runner.envs[renew]["SYNAPSE_PKI_LEAF_HOURS"] == "168"


def test_the_temp_file_is_exclusive_private_and_a_stale_one_is_replaced(tmp_path):
    from synapse.setup.rotate import _write_file

    target = tmp_path / "tok"
    victim = tmp_path / "victim"
    victim.write_text("keep")
    (tmp_path / "tok.tmp").symlink_to(victim)
    _write_file(target, "new\n")
    assert victim.read_text() == "keep" and target.read_text() == "new\n"
    assert stat.S_IMODE(target.stat().st_mode) == 0o600 and not (tmp_path / "tok.tmp").exists()
    stale = tmp_path / "tok.tmp"
    stale.write_text("old")
    stale.chmod(0o644)
    _write_file(target, "newer\n")
    assert stat.S_IMODE(target.stat().st_mode) == 0o600 and target.read_text() == "newer\n" and not stale.exists()


def test_env_tmp_is_gitignored():
    import subprocess
    assert subprocess.run(["git", "check-ignore", "-q", ".env.tmp"], cwd=REPO).returncode == 0


@pytest.mark.parametrize("name", ["staff-token", "redis-auth", "knowledge-read", "livekit"])
def test_rotate_with_nothing_initialised_is_rc_1_and_says_to_run_init(tmp_path, name):
    runner = EnvRunner()
    ctx, _ = make_ctx(tmp_path, run=runner)
    assert go(ctx, name, "--yes") == 1
    assert "run synapse init" in ctx.err.getvalue() and "Traceback" not in text(ctx) and runner.calls == []


@pytest.mark.parametrize("name,note", [("test-reset-token", "next `STACK_MTLS=1 scripts/stack.sh up --test`"), ("viewer-password", "run STACK_MTLS=1 scripts/stack.sh up"),
                                       ("otel-traces-token", "STACK_OTEL=1 scripts/stack.sh recreate otel-collector studio-assistant")])
def test_classes_without_consumers_recreate_nothing(tmp_path, name, note):
    ctx, _, runner, values = world(tmp_path)
    assert go(ctx, name, "--yes") == 0, text(ctx)
    assert note in ctx.out.getvalue() and runner.calls == []
    assert go(ctx, name) == 3 and "recreates: nothing" in ctx.out.getvalue()


@pytest.mark.parametrize("name", ["staff-token", "leaf", "ca"])
def test_rotate_refuses_when_the_shell_has_an_overlay_the_running_stack_lacks(tmp_path, monkeypatch, name):
    monkeypatch.setenv("STACK_DEMO", "1")
    monkeypatch.setenv("STACK_MTLS", "1")
    ctx, paths, runner, values = world(tmp_path, ps("synapse-callstate-1", "synapse-console-1"))
    with_ca(paths, True)
    before = tree(tmp_path)
    assert go(ctx, name, "--yes") == 3
    assert tree(tmp_path) == before
    assert f"Re-run: scripts/synapse rotate {name} --yes" in ctx.err.getvalue()
    assert calls(runner) == ["podman ps --format {{.Names}}"]
    assert_no_leak(text(ctx), values)


def test_rotate_reverse_direction_keeps_the_marker_that_is_running(tmp_path, monkeypatch):
    monkeypatch.setenv("STACK_DEMO", "1")
    monkeypatch.setenv("STACK_MTLS", "1")
    ctx, _, runner, _ = world(tmp_path, ps("synapse-callstate-1", "synapse-langfuse-tls-1"))
    assert go(ctx, "staff-token", "--yes") == 3
    assert "Re-run: STACK_MTLS=1 scripts/synapse rotate staff-token --yes" in ctx.err.getvalue()


def test_rotate_proceeds_with_an_overlay_when_nothing_is_running(tmp_path, monkeypatch):
    monkeypatch.setenv("STACK_DEMO", "1")
    monkeypatch.setenv("STACK_MTLS", "1")
    ctx, _, runner, _ = world(tmp_path, ps("other-agent-ee-1"))
    assert go(ctx, "staff-token", "--yes") == 0, text(ctx)
    assert any("recreate" in x for x in calls(runner))


def test_a_podman_timeout_is_treated_like_podman_absent(tmp_path):
    import subprocess

    def slow(a):
        if a[0] == "podman":
            raise subprocess.TimeoutExpired(a, 120)
        return RunResult(0, "")

    ctx, _, runner, _ = world(tmp_path, slow)
    assert go(ctx, "staff-token", "--yes") == 0, text(ctx)
    assert "Traceback" not in text(ctx) and "were not recreated" in ctx.out.getvalue()


def test_rotate_refuses_from_a_cloud_shell_when_the_running_stack_is_local(tmp_path):
    ps = RunResult(0, "synapse-agent-1\nsynapse-model-relay-1\n")
    ctx, paths, runner, values = world(tmp_path, {"podman ps": ps})
    with_ca(paths, True)
    before = tree(tmp_path)
    assert go(ctx, "livekit", "--yes") == 3
    assert "SYNAPSE_MODEL_PROFILE=local scripts/synapse rotate livekit --yes" in text(ctx)
    assert tree(tmp_path) == before and runner.calls == [["podman", "ps", "--format", "{{.Names}}"]]


def test_a_recreate_timeout_is_rc1_with_the_recovery_line_not_a_traceback(tmp_path):
    import subprocess

    def slow(a):
        if "recreate" in " ".join(a):
            raise subprocess.TimeoutExpired(a, 120)
        return RunResult(0, "")

    ctx, _, runner, _ = world(tmp_path, slow)
    assert go(ctx, "staff-token", "--yes") != 0
    assert "timed out" in text(ctx) and "Traceback" not in text(ctx)


def test_the_env_rewrite_is_synced_to_disk_before_and_after_the_rename(tmp_path, monkeypatch):
    import os
    from synapse.setup.rotate import _write_file

    synced = []
    monkeypatch.setattr(os, "fsync", lambda fd: synced.append(fd))
    _write_file(tmp_path / ".env", "A=1\n")
    assert len(synced) == 2 and (tmp_path / ".env").read_text() == "A=1\n"


def test_rotate_and_stack_sh_write_the_same_otel_traces_token_bytes(tmp_path, monkeypatch):
    # the collector's bearertokenauth compares the file's bytes: a trailing newline from one writer would 401 every span
    from synapse.setup import rotate
    from tests.test_stack_env import run as stack_run
    v = "ab" * 24
    stack = tmp_path / "stack"
    stack.mkdir()
    (stack / ".env").write_text(f"LIVEKIT_API_KEY=APIabc\nOTEL_TRACES_TOKEN={v}\n")
    assert stack_run(stack, fn="ensure_secret_files").returncode == 0
    monkeypatch.setattr(rotate.secrets, "token_hex", lambda n: v)
    ctx, paths, _, _ = world(tmp_path)
    assert go(ctx, "otel-traces-token", "--yes") == 0, text(ctx)
    assert (paths.root / ".secrets/otel/traces_token").read_bytes() == (stack / ".secrets/otel/traces_token").read_bytes() == v.encode()
