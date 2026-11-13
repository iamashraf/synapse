"""python -m synapse.providers status [--json] | check [--roles a,b]"""
import argparse
import json
import sys

from synapse.providers.config import ConfigError, load_config
from synapse.providers.registry import Providers
from synapse.specialists import FRONT_DOOR, names


def _line(row: dict) -> str:
    leaves = "yes" if row["data_leaves_machine"] else "no"
    return (f"{row['role']:<22} {row['entry']:<14} {row['kind']:<17} {row['model']:<24} "
            f"data leaves machine: {leaves}  probe: {row['probe']}")


def main(argv: list[str] | None = None, providers: Providers | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m synapse.providers")
    sub = ap.add_subparsers(dest="cmd", required=True)
    st = sub.add_parser("status")
    st.add_argument("--json", action="store_true")
    ck = sub.add_parser("check")
    ck.add_argument("--roles", default="")
    a = ap.parse_args(argv)
    try:
        p = providers or Providers(load_config())
    except ConfigError as e:
        print(f"config refused: {e}", file=sys.stderr)
        return 1
    if a.cmd == "status":
        rows = p.public_status()
        print(json.dumps(rows, indent=2) if a.json else "\n".join(_line(r) for r in rows))
        return 0
    roles = [r for r in a.roles.split(",") if r] or p.all_roles()
    report = p.startup_check(roles, agents=names() | {FRONT_DOOR} if not a.roles else ())
    for note in report.notes:
        print(f"note: {note}")
    for role, reasons in report.failed().items():
        for why in reasons:
            print(f"REFUSED {why}")
    return 1 if report.failed() else 0


if __name__ == "__main__":
    raise SystemExit(main())
