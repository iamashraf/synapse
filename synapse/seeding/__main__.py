"""python -m synapse.seeding <construct>|list|all [--dry-run] [--check] [--force] [--pack platform,sample-bank,slate:NAME]"""
import argparse
import os
import sys
from collections.abc import Mapping
from pathlib import Path

from .core import FAILED, OK, PACKS, REFUSED, Ctx, Refuse, run
from .registry import ORDER, REGISTRY

ROOT = Path(__file__).resolve().parents[2]


def _packs(raw: str, root: Path) -> tuple[str, ...]:
    packs = tuple(p for p in raw.split(",") if p)
    for p in packs:
        if p not in PACKS and not (p.startswith("slate:") and (root / "seed" / "slates" / p[6:]).is_dir()):
            raise Refuse(f"unknown pack {p!r}: use platform, sample-bank or slate:<name> of a folder in seed/slates")
    return packs


def main(argv=None, env: Mapping[str, str] | None = None, root: Path = ROOT, http=None, out=print) -> int:
    env = os.environ if env is None else env
    ap = argparse.ArgumentParser(prog="scripts/seed", description=__doc__)
    ap.add_argument("construct", choices=[*ORDER, "list", "all"])
    ap.add_argument("--dry-run", action="store_true", help="print what would change; exit 3 if anything would")
    ap.add_argument("--check", action="store_true", help="change nothing; exit 3 on any drift")
    ap.add_argument("--force", action="store_true", help="also replace what someone else made")
    ap.add_argument("--reset", action="store_true", help="callers only: replace C2001..C2003 with new credentials")
    ap.add_argument("--pack", default=",".join(PACKS), help="seed packs to read, comma separated")
    args = ap.parse_args(argv)  # a usage error exits 2
    try:
        if args.dry_run and args.check:
            raise Refuse("use --dry-run or --check, not both")
        if args.construct == "list":
            for n in ORDER:
                c = REGISTRY[n]
                out(f"{n:<14} {c.klass}  needs: {', '.join(c.requires) or '-':<12} {c.summary}")
            return OK
        ctx = Ctx(root=root, env=env, packs=_packs(args.pack, root), force=args.force, reset=args.reset, http=http, out=out)
        worst = OK
        for name in (ORDER if args.construct == "all" else [args.construct]):
            code = run(REGISTRY[name], ctx, REGISTRY, dry_run=args.dry_run, check=args.check)
            if code in (FAILED, REFUSED):
                return code
            worst = max(worst, code)
        return worst
    except Refuse as e:
        print(str(e), file=sys.stderr)
        return REFUSED


if __name__ == "__main__":
    sys.exit(main())
