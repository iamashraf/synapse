"""The flow shell command: python -m synapse.flow <command>. Publishing is a shell action with a single signer (the OS
user, channel `shell`). Exit codes: 0 done, 1 refused or failed (the reason is on stderr), 2 bad usage.

A reason is one argument and is never passed through a shell."""
import argparse
import getpass
import sys
from pathlib import Path

from synapse.flow import lines, simulate, store
from synapse.flow.connectors import ConnectorExportError, publish_catalogue
from synapse.flow.loader import FlowFormatError, load_file
from synapse.flow.validate import validate
from synapse.prompts.registry import PROMPTS_ROOT

CHANNEL = "shell"


def _flow_at_version(spec: str) -> tuple[str, str]:
    flow, at, version = spec.partition("@")
    if not at or not flow or not version:
        raise argparse.ArgumentTypeError("expected <flow>@<version>, for example lost_card_line@v001")
    return flow, version


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="python -m synapse.flow")
    sub = p.add_subparsers(dest="command", required=True)
    sub.add_parser("status")
    sub.add_parser("audit")
    sub.add_parser("validate").add_argument("file", type=Path)
    q = sub.add_parser("add")
    q.add_argument("flow")
    q.add_argument("file", type=Path)
    for name in ("publish", "reject"):
        q = sub.add_parser(name)
        q.add_argument("flow")
        q.add_argument("version")
        q.add_argument("--reason", required=True)
    q = sub.add_parser("rollback")
    q.add_argument("flow")
    q.add_argument("--reason", required=True)
    q = sub.add_parser("bind")
    q.add_argument("line")
    q.add_argument("target", type=_flow_at_version, metavar="FLOW@VERSION")
    q.add_argument("--number")
    q.add_argument("--label")
    q.add_argument("--test-only", action="store_true")
    sub.add_parser("unbind").add_argument("line")
    return p


def main(argv: list[str] | None = None, *, root: Path = store.FLOWS_ROOT, prompts_root: Path = PROMPTS_ROOT) -> int:
    args = _parser().parse_args(argv)
    who = {"actor": getpass.getuser(), "channel": CHANNEL}
    try:
        return _run(args, who, root, prompts_root)
    except (ValueError, OSError, FlowFormatError, ConnectorExportError) as e:  # PublishRefused, FlowRegistryError, AuditChainError, bad names
        print(f"refused: {e}", file=sys.stderr)
        return 1


def _run(args: argparse.Namespace, who: dict, root: Path, prompts_root: Path) -> int:
    cmd = args.command
    if cmd == "validate":
        doc, _ = load_file(args.file)
        cat = publish_catalogue(required=False)  # publish mode when TOOLS_EXPORT is set, else load mode with a warning
        issues = [*validate(doc, cat, prompts_root=prompts_root).issues, *simulate.walk(doc, cat).issues]
        for i in issues:
            print(f"{i.code}\t{i.step or '-'}\t{i.message}")
        return 1 if issues else 0
    if cmd == "add":
        text = args.file.read_text(encoding="utf-8")
        fmt = "json" if args.file.suffix == ".json" else "yaml"
        change = store.add_candidate(args.flow, text, fmt=fmt, root=root, prompts_root=prompts_root, **who)
        print(change.message)
    elif cmd == "publish":
        print(store.publish(args.flow, args.version, approval=None, reason=args.reason, root=root,
                            prompts_root=prompts_root, **who).message)
    elif cmd == "reject":
        print(store.reject(args.flow, args.version, args.reason, root=root, **who).message)
    elif cmd == "rollback":
        print(store.rollback(args.flow, args.reason, root=root, prompts_root=prompts_root, **who).message)
    elif cmd == "bind":
        flow, version = args.target
        lines.bind(args.line, flow, version, number=args.number, label=args.label or args.line,
                   exposure="test_only" if args.test_only else "public", approval=None, root=root, **who)
        print(f"{args.line} -> {flow}@{version}")
    elif cmd == "unbind":
        lines.unbind(args.line, root=root, **who)
        print(f"{args.line} unbound")
    elif cmd == "status":
        for f in store.list_flows(root):
            print(f"{f['flow']} active={f['active']}")
            for v in f["versions"]:
                print(f"  {v['version']} {v['state']} {v['sha256'][:12]} {v['actor']} {v['channel']} {v['at']}")
        for ln in lines.list_lines(root):
            print(f"line {ln['id']} -> {ln['flow']}@{ln['version']} ({ln['exposure']}) {ln['label']}")
    elif cmd == "audit":
        head = store.verify_audit(root)
        for row in store.audit_rows(root):
            print(f"{row['seq']} {row['at']} {row['actor']}/{row['channel']} {row['action']} "
                  f"{row['flow']}@{row['version']} {row['reason']}")
        print(f"head {head}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
