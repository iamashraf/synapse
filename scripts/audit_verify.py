"""Verify an audit log directory, or create an audit key.

  audit_verify.py verify --log-dir D --key-dir K [--expect SUB]
      verifies every chain in D and below. exit 0 clean, 1 broken chain or no rows (in any chain, in D at all, or in D/SUB),
      2 clean live chains with .broken files
  audit_verify.py keygen --key-dir K [--if-absent] prints the new key id only, never key bytes
"""
import argparse
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))  # run as a script
from synapse.audit.keys import KeyRing, keygen
from synapse.audit.verify import HEAD, segments, verify_dir


def chains(root: Path) -> list[Path]:
    """Every directory at or under `root` that holds chain files, whatever its name (symlinks are not followed)."""
    found = (Path(d) for d, _, _ in os.walk(root))
    return sorted(d for d in found if segments(d) or (d / HEAD).exists() or any(d.glob("audit-*.jsonl.broken")))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    v = sub.add_parser("verify")
    v.add_argument("--log-dir", required=True, type=Path)
    v.add_argument("--key-dir", required=True, type=Path)
    v.add_argument("--expect", help="a chain that must be there, relative to --log-dir")
    k = sub.add_parser("keygen")
    k.add_argument("--key-dir", required=True, type=Path)
    k.add_argument("--if-absent", action="store_true")
    args = ap.parse_args(argv)
    if args.cmd == "keygen":
        print(keygen(args.key_dir, if_absent=args.if_absent))
        return 0
    try:
        ring = KeyRing(args.key_dir)
    except ValueError as e:  # a missing or loose key folder: the message names the folder, never a key
        print(f"error {e}", file=sys.stderr)
        return 1
    dirs = chains(args.log_dir)
    if not dirs or (args.expect and args.log_dir / args.expect not in dirs):
        print(f"broken no_chain {args.expect or '.'}")
        return 1
    rows = segs = 0
    aside = []
    for d in dirs:
        rep, rel = verify_dir(d, ring), d.relative_to(args.log_dir)
        if not rep.ok:
            e = rep.error
            print(f"broken {e.code} {rel / e.file}:{e.line} seq={e.seq}")
            return 1
        if not rep.rows:
            print(f"broken no_rows {rel}")
            return 1
        rows, segs = rows + rep.rows, segs + rep.segments
        aside += [str(rel / f) for f in rep.broken_files]
    print(f"ok rows={rows} segments={segs}")
    if aside:
        print("set aside " + " ".join(aside))
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
