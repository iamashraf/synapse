import stat
import subprocess

import pytest

from scripts.pki import folders
from synapse.setup import cli, init
from synapse.setup.ctx import RunResult
from tests.setup_helpers import FakeRunner, assert_no_leak, make_ctx, seed_secrets
from tests.test_stack_setup_cmds import make_root

pytestmark = pytest.mark.usefixtures("operator_shell")  # runs the operator scripts

HINT = "podman is not answering; start the podman machine, then re-run init"


def world(tmp_path, *, renew_rc=0, volumes="", podman_up=True):
    """The real stack.sh in a temp root; pki.py calls are recorded and faked by writing the files it would make."""
    root, env, _log = make_root(tmp_path)
    b = tmp_path / "bin"
    vol = f'echo "{volumes}"; exit 0' if podman_up else "exit 1"
    (b / "podman").write_text(f'#!/bin/sh\n[ "$1 $2" = "volume ls" ] && {{ {vol}; }}\nexit 0\n')
    state = {"renew_rc": renew_rc, "podman_up": podman_up}

    def answers(argv):
        if argv[-1] == "ensure-secrets":
            p = subprocess.run(argv, capture_output=True, text=True, env=env, timeout=60)
            return RunResult(p.returncode, p.stdout + p.stderr)
        if argv[:2] == ["podman", "volume"]:
            return RunResult(0 if state["podman_up"] else 1, "")
        if argv[-2:] == ["init", "--if-absent"]:
            (root / ".pki/ca").mkdir(parents=True, exist_ok=True)
            (root / ".pki/ca/ca.key").write_text("x")
        elif argv[-1] == "renew":
            if state["renew_rc"]:
                return RunResult(state["renew_rc"], "renew failed: boom")
            for f, _, _ in folders():
                (root / ".pki/live" / f).mkdir(parents=True, exist_ok=True)
                (root / ".pki/live" / f / "tls.crt").write_text("x")
        return RunResult(0, "")

    runner = FakeRunner(answers)
    ctx, paths = make_ctx(root, run=runner)
    return ctx, paths, runner, state, env


def go(ctx, *argv):
    return cli.main(["init", *argv], ctx)


def pki_calls(runner):
    return [c for c in runner.calls if any(a.endswith("pki.py") for a in c)]


def test_init_dry_run_runs_nothing_and_lists_names(tmp_path):
    ctx, paths, runner, _, _ = world(tmp_path)
    values = seed_secrets(paths)
    (paths.secrets_dir / "knowledge/read_token").unlink()
    snap = lambda: sorted((str(p.relative_to(tmp_path)), stat.S_IMODE(p.stat().st_mode), p.read_bytes() if p.is_file() else None)
                          for p in tmp_path.rglob("*") if not p.is_symlink() and "bin" not in p.relative_to(tmp_path).parts[:1])
    before = snap()
    assert go(ctx, "--dry-run") == 0
    assert snap() == before
    out = ctx.out.getvalue()
    assert runner.calls == []
    assert "would create: " in out and "knowledge-read" in out
    assert "exists: " in out and "staff-token" in out
    assert ".secrets/knowledge/read_token" in out
    assert_no_leak(out + ctx.err.getvalue(), values)


def test_init_creates_then_a_second_init_keeps_everything(tmp_path):
    ctx, paths, runner, _, _ = world(tmp_path)
    assert go(ctx) == 0, ctx.err.getvalue()
    assert "created: " in ctx.out.getvalue() and "ensure-secrets" in " ".join(runner.calls[0])
    assert init.present(paths) >= {"staff-token", "livekit", "ca", "leaf", "audit-callstate", "langfuse-salt", "dob-pepper"}
    files = [p for p in (paths.root / ".secrets").rglob("*") if p.is_file()] + [paths.env_file, paths.out_dir / "staff_token"]
    before = {p: p.read_bytes() for p in files}
    ctx.out.truncate(0), ctx.out.seek(0)
    assert go(ctx) == 0
    out = ctx.out.getvalue()
    assert "created: " not in out and "kept: " in out and "staff-token" in out
    assert {p: p.read_bytes() for p in files} == before


def test_init_never_prints_a_secret_value(tmp_path):
    ctx, paths, _, _, _ = world(tmp_path)
    values = seed_secrets(paths)
    assert go(ctx) == 0
    assert_no_leak(ctx.out.getvalue() + ctx.err.getvalue(), values)


def test_init_refuses_a_missing_nonregenerable_key_when_volumes_exist(tmp_path):
    ctx, paths, _, _, _ = world(tmp_path, volumes="synapse_langfuse_pg")
    values = seed_secrets(paths)
    (paths.root / ".secrets/langfuse/salt").unlink()
    before = paths.env_file.read_bytes()
    assert go(ctx, "--leaf-hours", "336") == 3
    assert not (paths.pki_dir / "leaf_hours").exists()
    text = ctx.out.getvalue() + ctx.err.getvalue()
    assert "init refused: LANGFUSE_SALT; no Langfuse value was written" in text and HINT not in text and "init stopped" not in text
    assert paths.env_file.read_bytes() == before and not (paths.root / ".secrets/langfuse/salt").exists()
    assert_no_leak(text, values)


def test_init_rerun_after_a_failed_pki_step_completes_and_keeps_existing_secrets(tmp_path):
    ctx, paths, runner, state, _ = world(tmp_path, renew_rc=1)
    paths.out_dir.mkdir(parents=True)
    token = paths.out_dir / "staff_token"
    token.write_text("keep-me\n")
    token.chmod(0o600)
    (paths.root / ".env.tmp").write_text("junk")
    (paths.pki_dir / "ca").mkdir(parents=True)
    assert go(ctx) == 1
    assert "created: " in ctx.out.getvalue() and "livekit" in ctx.out.getvalue()
    assert "renew failed" in ctx.err.getvalue()
    state["renew_rc"] = 0
    assert go(ctx) == 0
    assert token.read_text() == "keep-me\n"
    assert init.present(paths) >= {"staff-token", "ca", "leaf"}


def test_init_leaf_hours_writes_the_file_and_validates(tmp_path):
    ctx, paths, runner, _, _ = world(tmp_path)
    assert go(ctx, "--leaf-hours", "5") == 2
    assert not (paths.pki_dir / "leaf_hours").exists() and runner.calls == []
    assert go(ctx, "--leaf-hours", "336") == 0
    f = paths.pki_dir / "leaf_hours"
    assert f.read_text().strip() == "336" and stat.S_IMODE(f.stat().st_mode) == 0o600


def test_init_prints_the_podman_hint_when_podman_is_down(tmp_path):
    ctx, paths, _, _, _ = world(tmp_path, podman_up=False)
    paths.env_file.write_text("LIVEKIT_API_KEY=a\n")
    paths.env_file.chmod(0o600)
    assert go(ctx) == 1
    text = ctx.out.getvalue() + ctx.err.getvalue()
    assert HINT in text
    assert "created:" not in text and "ok" not in text.lower().replace("not answering", "")


def test_init_sets_modes_600_700(tmp_path):
    ctx, paths, _, _, _ = world(tmp_path)
    assert go(ctx) == 0
    for p in (paths.env_file, paths.out_dir / "staff_token", paths.secrets_dir / "demo/dob_pepper", paths.secrets_dir / "studio/token"):
        assert stat.S_IMODE(p.stat().st_mode) == 0o600, p
    for d in (paths.secrets_dir / "studio", paths.secrets_dir / "knowledge", paths.secrets_dir / "audit/callstate"):
        assert stat.S_IMODE(d.stat().st_mode) == 0o700, d


def test_init_dry_run_validates_leaf_hours_too(tmp_path):
    ctx, paths, runner, _, _ = world(tmp_path)
    assert go(ctx, "--dry-run", "--leaf-hours", "5") == 2
    assert runner.calls == [] and "would create" not in ctx.out.getvalue()


def test_init_a_non_refusal_failure_returns_1(tmp_path):
    ctx, paths, _, state, _ = world(tmp_path, renew_rc=1)
    assert go(ctx) == 1
    assert "init stopped at" in ctx.err.getvalue() and "refused" not in ctx.err.getvalue()


def test_init_an_oserror_from_a_step_returns_1_without_a_traceback(tmp_path):
    def boom(argv):
        raise FileNotFoundError(2, "No such file or directory")
    ctx, paths = make_ctx(tmp_path, run=FakeRunner(boom))
    assert go(ctx) == 1
    assert "init stopped at" in ctx.err.getvalue() and "No such file" in ctx.err.getvalue()


def test_init_leaf_hours_flag_beats_an_exported_env_value_in_the_pki_children(tmp_path, monkeypatch):
    monkeypatch.setenv("SYNAPSE_PKI_LEAF_HOURS", "48")
    ctx, _, runner, _, _ = world(tmp_path)
    seen, inner = [], ctx.run
    ctx.run = lambda argv, *, env=None, tty=False: (seen.append((argv, env)), inner(argv, env=env, tty=tty))[1]
    assert go(ctx, "--leaf-hours", "336") == 0
    pki_envs = [e for a, e in seen if any(x.endswith("pki.py") for x in a)]
    assert len(pki_envs) == 2 and all(e["SYNAPSE_PKI_LEAF_HOURS"] == "336" for e in pki_envs)
    seen.clear()
    assert go(ctx) == 0
    assert all(e["SYNAPSE_PKI_LEAF_HOURS"] == "48" for a, e in seen if any(x.endswith("pki.py") for x in a))


def test_init_a_step_timeout_returns_1_without_a_traceback(tmp_path):
    import subprocess

    def slow(argv):
        raise subprocess.TimeoutExpired(argv, 120)
    ctx, paths = make_ctx(tmp_path, run=FakeRunner(slow))
    assert go(ctx) == 1
    assert "init stopped at" in ctx.err.getvalue() and "timed out" in ctx.err.getvalue()
