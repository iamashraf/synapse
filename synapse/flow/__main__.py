"""The flow shell command: python -m synapse.flow <command>. Publishing is a shell action with a single signer (the OS
user, channel `shell`). Exit codes: 0 done, 1 refused or failed (the reason is on stderr), 2 bad usage.

A flow is checked against the studio's active agents, read from the studio store named by STUDIO_DB (as the seed command
reads it). A reason is one argument and is never passed through a shell."""
import argparse
import getpass
import os
import sys
from collections.abc import Callable
from pathlib import Path

from synapse.flow import gate, lines, simulate, store
from synapse.flow.catalogue import Catalogue
from synapse.flow.connectors import ConnectorExportError, publish_catalogue
from synapse.flow.loader import FlowFormatError, load_file
from synapse.flow.lock import LockTimeout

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
    q.add_argument("--version", help="store as this new version, for example v001; the same content again changes nothing")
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


def studio_catalogue(env=os.environ) -> Catalogue:
    """The studio's flow catalogue: its active agents and what each grants. A missing store is refused, never empty."""
    path = env.get("STUDIO_DB")
    if not path or not Path(path).is_file():
        raise ValueError("STUDIO_DB must name the studio store: a flow is checked against the studio's active agents")
    import sqlite3

    from synapse.studio import bundle
    from synapse.studio.store import MIGRATIONS, Store
    # Store() applies pending migrations: read the version first, so a checkout newer than the running studio never upgrades its database
    ro = sqlite3.connect(f"{Path(path).resolve().as_uri()}?mode=ro", uri=True)
    try:
        row = ro.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
    except sqlite3.OperationalError:
        row = None
    finally:
        ro.close()
    have = int(row[0]) if row else 0
    if have != len(MIGRATIONS):
        raise ValueError(f"the studio database is at schema {have}, this code expects {len(MIGRATIONS)}: "
                         "run the studio on this version first (the shell never migrates it)")
    s = Store(Path(path))
    try:
        return bundle.store_activeset(s).to_flow_catalogue()
    finally:
        s.close()


def main(argv: list[str] | None = None, *, root: Path = store.FLOWS_ROOT, cat: Catalogue | None = None) -> int:
    """`cat` replaces the studio store (tests)."""
    args = _parser().parse_args(argv)
    who = {"actor": getpass.getuser(), "channel": CHANNEL}
    try:
        return _run(args, who, root, (lambda: cat) if cat is not None else studio_catalogue)
    except (ValueError, OSError, KeyError, RuntimeError, LockTimeout, FlowFormatError, ConnectorExportError) as e:  # PublishRefused, FlowRegistryError, AuditChainError, bad names
        print(f"refused: {e}", file=sys.stderr)
        return 1


def _run(args: argparse.Namespace, who: dict, root: Path, studio: Callable[[], Catalogue]) -> int:
    cmd = args.command
    if cmd == "validate":
        doc, _ = load_file(args.file)
        cat = publish_catalogue(studio(), required=False)  # publish mode when TOOLS_EXPORT is set, else load mode with a warning
        issues = [*gate.check(doc, cat, flows=store.active_docs(root)), *simulate.walk(doc, cat).issues]
        for i in issues:
            print(f"{i.code}\t{i.step or '-'}\t{i.message}")
        return 1 if issues else 0
    if cmd == "add":
        text = args.file.read_text(encoding="utf-8")
        fmt = "json" if args.file.suffix == ".json" else "yaml"
        change = store.add_candidate(args.flow, text, fmt=fmt, cat=studio(), root=root, version=args.version, **who)
        print(change.message)
    elif cmd == "publish":
        print(store.publish(args.flow, args.version, approval=None, reason=args.reason, cat=studio(), root=root,
                            **who).message)
    elif cmd == "reject":
        print(store.reject(args.flow, args.version, args.reason, root=root, **who).message)
    elif cmd == "rollback":
        print(store.rollback(args.flow, args.reason, cat=studio(), root=root, **who).message)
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
