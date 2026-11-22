import argparse
import importlib
import sys
from datetime import datetime, timezone

from synapse.setup.ctx import Ctx, real_runner
from synapse.setup.paths import Paths

MODULES = ("doctor", "init", "rotate", "trust")


def main(argv: list[str] | None = None, ctx: Ctx | None = None) -> int:
    ctx = ctx or Ctx(Paths.from_env(), real_runner, lambda: datetime.now(timezone.utc), sys.stdout, sys.stderr, sys.stdin.isatty())
    p = argparse.ArgumentParser(prog="synapse", description="Secrets and certificate setup for the Synapse stack.")
    sub = p.add_subparsers(dest="cmd", metavar="COMMAND")
    mods = {name: importlib.import_module(f"synapse.setup.{name}") for name in MODULES}
    for m in mods.values():
        m.add_parser(sub)
    try:
        args = p.parse_args(argv)
    except SystemExit as e:  # argparse exits 2 on a usage error, 0 on --help
        return e.code if isinstance(e.code, int) else 2
    if not args.cmd:
        p.print_usage(ctx.err)  # shortcut: the interactive prompt arrives with Task 9
        return 2
    return mods[args.cmd.split("-")[0]].run(args, ctx)  # trust-ca lives in the trust module
