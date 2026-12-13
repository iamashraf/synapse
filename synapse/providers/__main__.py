"""python -m synapse.providers status [--json] | probe ENTRY | check [--roles a,b] [--stack]"""
import argparse
import json
import sys

from synapse.providers.config import ConfigError, config_sha, load_config
from synapse.providers.registry import Providers
from synapse.providers import roles as agent_roles


def _line(row: dict) -> str:
    leaves = "yes" if row["data_leaves_machine"] else "no"
    return (f"{row['role']:<22} {row['entry']:<14} {row['kind']:<17} {row['model']:<24} "
            f"data leaves machine: {leaves}  probe: {row['probe']}"
            + (f"  prompt: {row['prompt']}" if "prompt" in row else ""))


def main(argv: list[str] | None = None, providers: Providers | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m synapse.providers")
    sub = ap.add_subparsers(dest="cmd", required=True)
    st = sub.add_parser("status")
    st.add_argument("--json", action="store_true")
    sub.add_parser("probe").add_argument("entry")
    ck = sub.add_parser("check")
    ck.add_argument("--roles", default="")
    ck.add_argument("--stack", action="store_true", help="check deploy/compose.yaml against the config instead")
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
    if a.cmd == "probe":
        from synapse.providers.probe import run_probe  # lazy: it builds an SDK client
        try:
            rec = run_probe(a.entry, p, root=p.root)
        except (KeyError, ValueError) as e:
            print(f"cannot probe {a.entry}: {e}", file=sys.stderr)
            return 1
        print(f"entry {rec.entry} ({rec.model}): {'PASSED' if rec.passed else 'FAILED'}")
        for name, ok in rec.checks.items():
            print(f"  {name:<16} {'not tested' if ok is None else ('ok' if ok else 'FAILED')}")
        for note in rec.notes:
            print(f"  {note}")
        return 0 if rec.passed else 1
    roles = [r for r in a.roles.split(",") if r] or p.all_roles()
    if a.stack:
        from synapse.providers import stackcheck  # lazy: it imports the egress proxy
        try:
            found = stackcheck.check_stack(p.cfg, stackcheck.COMPOSE, roles)
        except (OSError, ValueError, KeyError) as e:
            print(f"cannot check the stack: {e}")
            return 1
        for line in found:
            print(f"STACK {line}")
        print("note: only deploy/compose.yaml was read. The overlays stack.sh adds (local models, mTLS, relay) and providers.local.toml are not checked, so their egress and mounts are not.")
        print(f"note: {stackcheck.ledger_status()[1]}")
        print(f"note: config sha256 {config_sha()} (studio's /healthz shows the one it reads)")
        return 1 if found else 0
    report = p.startup_check(roles, agents=agent_roles.names() if not a.roles else ())
    for note in report.notes:
        print(f"note: {note}")
    for role, reasons in report.failed().items():
        for why in reasons:
            print(f"REFUSED {why}")
    return 1 if report.failed() else 0


if __name__ == "__main__":
    raise SystemExit(main())
