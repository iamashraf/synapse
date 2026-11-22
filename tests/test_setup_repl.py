import io
import re

import pytest

from synapse.setup import cli, repl
from synapse.pki.local_ca import LocalCA
from synapse.setup.ctx import RunResult
from synapse.setup.doctor import Check
from tests.setup_helpers import FakeRunner, assert_no_leak, make_ctx, seed_secrets


def drive(ctx, lines, stdin=None):
    out = io.StringIO()
    r = repl.Repl(ctx, stdin=stdin or io.StringIO(lines), stdout=out)
    r.cmdloop()
    return out.getvalue()


@pytest.mark.parametrize("checks,want", [
    ([Check("env.file", "fail", "")], "synapse init"),
    ([Check("pki.leaves", "fail", "")], "synapse init"),
    ([Check("keychain.trust", "fail", "")], "synapse trust-ca"),
    ([Check("pki.phase2", "fail", "")], "synapse rotate ca"),
    ([Check("pki.leaves", "warn", "")], "synapse rotate leaf"),
    ([Check("env.file", "fail", ""), Check("keychain.trust", "fail", "")], "synapse init"),
    ([Check("env.file", "ok", ""), Check("pki.leaves", "skip", "")], None),
    ([], None),
])
def test_next_step_rules(checks, want):
    assert repl.next_step(checks) == want


def test_repl_runs_the_same_handlers(tmp_path):
    ctx, _ = make_ctx(tmp_path)
    cli.main(["doctor"], ctx)
    want = ctx.out.getvalue()
    ctx2, _ = make_ctx(tmp_path)
    shown = drive(ctx2, "doctor\nexit\n")
    assert ctx2.out.getvalue() == want
    assert shown.startswith("synapse> ")


def test_repl_unknown_command_does_not_exit(tmp_path):
    ctx, _ = make_ctx(tmp_path)
    shown = drive(ctx, "bogus\ndoctor --nope\n'unbalanced\n\ndoctor --brief\nexit\n")
    assert "unknown command: bogus" in shown
    assert "rc 2" in shown  # the usage error did not end the session
    assert "env.file" in ctx.out.getvalue()  # the last doctor still ran


def test_repl_trust_ca_without_yes_prints_the_command_and_does_not_run_it(tmp_path):
    runner = FakeRunner(lambda argv: RunResult(1, ""))
    ctx, paths = make_ctx(tmp_path, run=runner, platform="darwin")
    LocalCA.create(paths.pki_dir / "ca", ctx.now())
    drive(ctx, "trust-ca\nexit\n")
    out = ctx.out.getvalue() + ctx.err.getvalue()
    assert "unknown command" not in out and "re-run with --yes" in out
    assert not any("add-trusted-cert" in " ".join(c) and "-d" in c and "security" == c[0] and c[1] == "add-trusted-cert" for c in runner.calls)


def test_repl_rotate_still_refuses_without_yes(tmp_path):
    runner = FakeRunner()
    ctx, paths = make_ctx(tmp_path, run=runner)
    values = seed_secrets(paths)
    shown = drive(ctx, "rotate dob-pepper\nexit\n")
    assert "dob-pepper cannot rotate" in ctx.out.getvalue() + ctx.err.getvalue()
    ctx.out.seek(0), ctx.out.truncate(), ctx.err.seek(0), ctx.err.truncate()
    drive(ctx, "rotate staff-token\nexit\n")
    assert "--yes" in ctx.out.getvalue() + ctx.err.getvalue()
    assert "rc 3" in shown and runner.calls == []
    assert_no_leak(shown + ctx.out.getvalue() + ctx.err.getvalue(), values)


@pytest.mark.parametrize("word", ["exit", "quit", "EOF"])
def test_repl_ends_on_exit_quit_and_eof(tmp_path, word):
    ctx, _ = make_ctx(tmp_path)
    shown = drive(ctx, "" if word == "EOF" else word + "\ndoctor\n")
    assert ctx.out.getvalue() == ""
    assert shown == "synapse> " + ("\n" if word == "EOF" else "")


def test_repl_help_lists_commands(tmp_path):
    ctx, _ = make_ctx(tmp_path)
    shown = drive(ctx, "help\nhelp doctor\nexit\n")
    assert "doctor" in shown and "trust-ca" in shown and "--brief" in shown


def test_repl_keyboard_interrupt_cancels_the_line_not_the_session(tmp_path):
    class Stdin(io.StringIO):
        hit = False

        def readline(self, *a):
            if not self.hit:
                self.hit = True
                raise KeyboardInterrupt
            return super().readline(*a)

    ctx, _ = make_ctx(tmp_path)
    drive(ctx, None, stdin=Stdin("doctor --brief\nexit\n"))
    assert "env.file" in ctx.out.getvalue()


def test_repl_handler_crash_does_not_end_the_session_or_leak(tmp_path, monkeypatch):
    def boom(argv, ctx):
        raise RuntimeError("secret-value")
    monkeypatch.setattr(cli, "main", boom)
    ctx, _ = make_ctx(tmp_path)
    shown = drive(ctx, "doctor\nexit\n")
    assert "crashed: RuntimeError" in shown and "secret-value" not in shown
    assert shown.count("synapse> ") == 2
    r = repl.Repl(ctx, stdin=io.StringIO("exit\n"), stdout=io.StringIO())
    assert r.cmdloop() is None


def test_bare_synapse_on_a_non_tty_prints_usage_rc_2(tmp_path):
    ctx, _ = make_ctx(tmp_path)
    assert cli.main([], ctx) == 2
    assert "usage: synapse" in ctx.err.getvalue()


def test_bare_synapse_on_a_tty_starts_the_prompt(tmp_path, monkeypatch):
    seen = []
    monkeypatch.setattr(repl, "start", lambda ctx: seen.append(ctx) or 0)
    ctx, _ = make_ctx(tmp_path)
    ctx.tty = True
    assert cli.main([], ctx) == 0 and seen == [ctx]


def test_start_runs_doctor_once_and_summarises_that_run(tmp_path, monkeypatch):
    ctx, _ = make_ctx(tmp_path)
    monkeypatch.setattr(repl.Repl, "cmdloop", lambda self, intro=None: None)
    calls = []
    real = repl.run_checks
    monkeypatch.setattr(repl, "run_checks", lambda c, **kw: calls.append(kw) or real(c, **kw))
    assert repl.start(ctx) == 0
    checks = real(ctx)
    bad = sum(c.status == "fail" for c in checks)
    assert calls == [{}]
    assert f"{len(checks)} checks, {bad} failing\n" in ctx.out.getvalue()
    assert bad > 0 and "next: synapse init" in ctx.out.getvalue()


def test_start_on_a_healthy_summary_has_no_next_line(tmp_path, monkeypatch):
    ctx, _ = make_ctx(tmp_path)
    monkeypatch.setattr(repl.Repl, "cmdloop", lambda self, intro=None: None)
    monkeypatch.setattr(repl, "run_checks", lambda c, **kw: [Check("env.file", "ok", "")])
    repl.start(ctx)
    assert ctx.out.getvalue() == "1 checks, 0 failing\n"


def test_repl_never_prints_a_secret_value(tmp_path):
    ctx, paths = make_ctx(tmp_path)
    values = seed_secrets(paths)
    shown = drive(ctx, "doctor\ndoctor --json\nstatus\nrotate staff-token\nexit\n")
    assert_no_leak(shown + ctx.out.getvalue() + ctx.err.getvalue(), values)
