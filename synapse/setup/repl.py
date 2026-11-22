"""Interactive prompt: every typed line goes through cli.main, so a command behaves as on the command line."""
import cmd
import contextlib
import shlex

from synapse.setup import cli
from synapse.setup.ctx import Ctx
from synapse.setup.doctor import Check, run_checks, render_text

_INIT = {"env.file", "env.keys", "secret.files", "audit.keys", "pki.ca", "pki.leaves"}


def next_step(checks: list[Check]) -> str | None:
    by = {(c.id, c.status) for c in checks}
    if any((i, "fail") in by for i in _INIT):
        return "synapse init"
    if ("keychain.trust", "fail") in by:
        return "synapse trust-ca"
    if ("pki.phase2", "fail") in by:
        return "synapse rotate ca"
    if ("pki.leaves", "warn") in by:
        return "synapse rotate leaf"
    return None


class Repl(cmd.Cmd):
    prompt = "synapse> "

    def __init__(self, ctx: Ctx, stdin=None, stdout=None):
        super().__init__(stdin=stdin, stdout=stdout or ctx.out)
        self.ctx = ctx
        self.use_rawinput = stdin is None  # injected stdin: plain readline, prompt written to stdout

    def _dispatch(self, argv: list[str]) -> None:
        # argparse writes usage and --help to sys.stdout/stderr: point them at this session's streams
        with contextlib.redirect_stdout(self.stdout), contextlib.redirect_stderr(self.ctx.err):
            try:
                rc = cli.main(argv, self.ctx)
            except SystemExit as e:
                rc = e.code if isinstance(e.code, int) else 1
            except Exception as e:  # the session outlives any one command; class name only, a message could carry a value
                self.stdout.write(f"{argv[0]} crashed: {type(e).__name__}\n")
                return
        if rc:
            self.stdout.write(f"rc {rc}\n")

    def default(self, line: str) -> None:
        try:
            argv = shlex.split(line)
        except ValueError as e:
            self.stdout.write(f"cannot parse that line: {e}\n")
            return
        if argv[0] not in cli.build_parser()[1].choices and not argv[0].startswith("-"):
            self.stdout.write(f"unknown command: {argv[0]} (type help)\n")
            return
        self._dispatch(argv)

    def emptyline(self) -> None:
        pass

    def do_help(self, arg: str) -> None:
        self._dispatch(shlex.split(arg) + ["--help"] if arg.strip() else ["--help"])

    def do_exit(self, arg: str) -> bool:
        return True

    do_quit = do_exit

    def do_EOF(self, arg: str) -> bool:
        self.stdout.write("\n")  # ends the prompt line
        return True

    def cmdloop(self, intro=None) -> None:
        while True:
            try:
                return super().cmdloop(intro)
            except KeyboardInterrupt:  # cancels the line, not the session
                self.stdout.write("\n")


def start(ctx: Ctx) -> int:
    checks = run_checks(ctx)  # never fails the session
    bad = [c for c in checks if c.status == "fail"]
    ctx.out.write(f"{len(checks)} checks, {len(bad)} failing\n")
    step = next_step(checks)
    if step:
        ctx.out.write(f"next: {step}\n")
    Repl(ctx).cmdloop()
    return 0
