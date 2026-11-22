import argparse
import importlib
import sys
from datetime import datetime, timezone

from synapse.setup.ctx import Ctx, real_runner
from synapse.setup.paths import Paths

MODULES = ("doctor", "init", "rotate", "trust", "ops")


def build_parser():
    p = argparse.ArgumentParser(prog="synapse", description="Secrets and certificate setup for the Synapse stack.")
    sub = p.add_subparsers(dest="cmd", metavar="COMMAND")
    mods = {name: importlib.import_module(f"synapse.setup.{name}") for name in MODULES}
    for m in mods.values():
        m.add_parser(sub)
    return p, sub


def main(argv: list[str] | None = None, ctx: Ctx | None = None) -> int:
    ctx = ctx or Ctx(Paths.from_env(), real_runner, lambda: datetime.now(timezone.utc), sys.stdout, sys.stderr, sys.stdin.isatty())
    p, _ = build_parser()
    try:
        args = p.parse_args(argv)
    except SystemExit as e:  # argparse exits 2 on a usage error, 0 on --help
        return e.code if isinstance(e.code, int) else 2
    if not args.cmd:
        if ctx.tty:
            from synapse.setup import repl
            return repl.start(ctx)
        p.print_usage(ctx.err)
        return 2
    return args.run(args, ctx)
