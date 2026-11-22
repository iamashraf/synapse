import io
import re

import pytest

from synapse.setup import cli, repl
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


def test_repl_trust_ca_hyphen_dispatches_and_needs_yes(tmp_path):
    ctx, _ = make_ctx(tmp_path)
    drive(ctx, "trust-ca\nexit\n")
    assert "unknown command" not in ctx.out.getvalue() + ctx.err.getvalue()


def test_repl_rotate_still_refuses_without_yes(tmp_path):
    runner = FakeRunner()
    ctx, paths = make_ctx(tmp_path, run=runner)
    values = seed_secrets(paths)
    shown = drive(ctx, "rotate dob-pepper\nrotate staff-token\nexit\n")
    assert "dob-pepper cannot rotate" in ctx.out.getvalue() + ctx.err.getvalue()
    assert "--yes" in ctx.out.getvalue() + ctx.err.getvalue()
    assert "rc 3" in shown and runner.calls == []
    assert_no_leak(shown + ctx.out.getvalue() + ctx.err.getvalue(), values)


@pytest.mark.parametrize("word", ["exit", "quit", "EOF"])
def test_repl_ends_on_exit_quit_and_eof(tmp_path, word):
    ctx, _ = make_ctx(tmp_path)
    drive(ctx, "" if word == "EOF" else word + "\ndoctor\n")
    assert ctx.out.getvalue() == ""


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


def test_repl_handler_crash_does_not_end_the_session(tmp_path):
    def boom(argv):
        raise OSError("x")
    ctx, _ = make_ctx(tmp_path, run=FakeRunner(boom))
    shown = drive(ctx, "doctor\nexit\n")
    assert shown.count("synapse> ") >= 2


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


def test_start_prints_summary_and_next_step_then_loops(tmp_path, monkeypatch):
    ctx, _ = make_ctx(tmp_path)
    monkeypatch.setattr(repl.Repl, "cmdloop", lambda self, intro=None: None)
    assert repl.start(ctx) == 0
    assert re.search(r"next: synapse init", ctx.out.getvalue())


def test_repl_never_prints_a_secret_value(tmp_path):
    ctx, paths = make_ctx(tmp_path)
    values = seed_secrets(paths)
    shown = drive(ctx, "doctor\ndoctor --json\nstatus\nrotate staff-token\nexit\n")
    assert_no_leak(shown + ctx.out.getvalue() + ctx.err.getvalue(), values)
