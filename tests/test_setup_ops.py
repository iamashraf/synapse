import pytest

from synapse.setup import cli
from synapse.setup.ctx import RunResult
from tests.setup_helpers import FakeRunner, assert_no_leak, make_ctx

PW = "hunter2-Zebra-91"


class EnvRunner(FakeRunner):
    def __init__(self, answers=None):
        super().__init__(answers)
        self.kw: list = []

    def __call__(self, argv, *, env=None, tty=False):
        self.kw.append({"env": env, "tty": tty})
        return super().__call__(argv, env=env, tty=tty)


def world(tmp_path, answers=None):
    r = EnvRunner(answers)
    ctx, paths = make_ctx(tmp_path, run=r)
    return ctx, paths, r


def go(ctx, *argv):
    return cli.main(list(argv), ctx)


def joined(r):
    return [" ".join(c) for c in r.calls]


def test_status_runs_stack_status_then_pki_status(tmp_path):
    ctx, paths, r = world(tmp_path)
    paths.pki_dir.mkdir()
    assert go(ctx, "status") == 0
    j = joined(r)
    assert j[0].endswith("scripts/stack.sh status")
    assert j[1].endswith("scripts/pki.py status")


def test_status_returns_first_nonzero_rc_and_runs_both(tmp_path):
    ctx, paths, r = world(tmp_path, lambda a: RunResult(4, "down") if "stack.sh" in " ".join(a) else RunResult(1, "x"))
    paths.pki_dir.mkdir()
    assert go(ctx, "status") == 4
    assert len(r.calls) == 2


def test_status_without_pki_dir_skips_pki_and_without_tools_reports(tmp_path):
    ctx, _, r = world(tmp_path)
    assert go(ctx, "status") == 0
    assert len(r.calls) == 1 and "synapse init" in ctx.out.getvalue()

    def boom(argv):
        raise FileNotFoundError(2, "No such file")
    ctx2, _, _ = world(tmp_path, boom)
    assert go(ctx2, "status") == 1
    assert "Traceback" not in ctx2.err.getvalue() and ctx2.err.getvalue()


def test_seed_demo_sets_stack_demo_and_passes_rotate(tmp_path):
    ctx, _, r = world(tmp_path, {"sh": RunResult(0, "seeded alice\n")})
    assert go(ctx, "seed", "demo") == 0
    assert joined(r)[0].endswith("scripts/stack.sh seed")
    assert r.kw[0]["env"]["STACK_DEMO"] == "1"
    assert "seeded alice" in ctx.out.getvalue()
    ctx, _, r = world(tmp_path)
    assert go(ctx, "seed", "demo", "--rotate") == 0
    assert joined(r)[0].endswith("scripts/stack.sh seed --rotate")


def test_seed_callers_is_not_a_command(tmp_path):
    ctx, _, r = world(tmp_path)
    assert go(ctx, "seed", "callers") == 2 and not r.calls


def test_seed_demo_failure_and_missing_tool_are_rc1(tmp_path):
    ctx, _, _ = world(tmp_path, {"sh": RunResult(7, "bad")})
    assert go(ctx, "seed", "demo") == 7

    def boom(argv):
        raise OSError(2, "gone")
    ctx, _, _ = world(tmp_path, boom)
    assert go(ctx, "seed", "demo") == 1


@pytest.mark.parametrize("argv", [
    ["user", "add", "bob", "--role", "root"],
    ["user", "add", "bob", "--roles", "admin,root"],
    ["user", "add", "bob", "--roles", ""],
    ["user", "add", "-x", "--role", "admin"],
    ["user", "add", " ", "--role", "admin"],
    ["user", "add", "n" * 65, "--role", "admin"],
    ["user", "add", "bob"],
    ["user", "add", "bob", "--role", "admin", "--roles", "agent"],
])
def test_user_add_checks_role_before_running_anything(tmp_path, argv):
    ctx, _, r = world(tmp_path)
    assert go(ctx, *argv) == 2
    assert not r.calls


def test_user_add_requires_a_running_console_container(tmp_path):
    ctx, _, r = world(tmp_path, lambda a: RunResult(1, "no such object"))
    assert go(ctx, "user", "add", "bob", "--role", "admin") == 1
    assert "console container is not running; start the stack first" in ctx.err.getvalue()
    assert all("exec" not in c for c in joined(r))

    def boom(argv):
        raise FileNotFoundError(2, "podman")
    ctx, _, _ = world(tmp_path, boom)
    assert go(ctx, "user", "add", "bob", "--role", "admin") == 1
    assert "podman" in ctx.err.getvalue() and "Traceback" not in ctx.err.getvalue()


def test_user_add_uses_tty_and_captures_nothing(tmp_path):
    ctx, _, r = world(tmp_path, lambda a: RunResult(0, "true\n") if "inspect" in a else RunResult(0, ""))
    assert go(ctx, "user", "add", "bob", "--role", "admin") == 0
    assert joined(r)[-1] == "podman exec -it synapse-console-1 python -m synapse.console users add bob --role admin"
    assert r.kw[-1]["tty"] is True
    ctx, _, r = world(tmp_path, lambda a: RunResult(0, "true\n"))
    assert go(ctx, "user", "add", "bob", "--roles", "agent,admin") == 0
    assert joined(r)[-1].endswith("users add bob --roles agent,admin")


def test_user_add_inspect_not_true_means_not_running(tmp_path):
    ctx, _, _ = world(tmp_path, lambda a: RunResult(0, "false\n"))
    assert go(ctx, "user", "add", "bob", "--role", "admin") == 1


def test_user_add_passes_exec_rc_through(tmp_path):
    ctx, _, _ = world(tmp_path, lambda a: RunResult(0, "true\n") if "inspect" in a else RunResult(1, ""))
    assert go(ctx, "user", "add", "bob", "--role", "admin") == 1


def test_wrappers_never_print_a_secret_value(tmp_path):
    ctx, paths, r = world(tmp_path, lambda a: RunResult(0, "true\n"))
    paths.pki_dir.mkdir()
    for argv in (["status"], ["seed", "demo"], ["user", "add", "bob", "--role", "admin"]):
        go(ctx, *argv)
    assert_no_leak(ctx.out.getvalue() + ctx.err.getvalue(), {PW})
    assert "password" not in ctx.out.getvalue().lower()


@pytest.mark.parametrize("argv", [["status"], ["seed", "demo"], ["user", "add", "bob", "--role", "admin"]])
def test_a_runner_timeout_is_rc1_with_a_message_not_a_traceback(tmp_path, argv):
    import subprocess

    def slow(a):
        raise subprocess.TimeoutExpired(a, 120)
    ctx, paths, _ = world(tmp_path, slow)
    paths.pki_dir.mkdir()
    assert go(ctx, *argv) == 1
    out = ctx.out.getvalue() + ctx.err.getvalue()
    assert "timed out" in out and "Traceback" not in out
    assert_no_leak(out, {PW})


def test_real_runner_has_no_timeout_for_tty_and_120_otherwise(monkeypatch):
    import subprocess
    from synapse.setup.ctx import real_runner
    seen = []

    def fake(argv, **kw):
        seen.append(kw["timeout"])
        return subprocess.CompletedProcess(argv, 0, "", "")
    monkeypatch.setattr(subprocess, "run", fake)
    real_runner(["x"], tty=True)
    real_runner(["x"])
    assert seen == [None, 120]
