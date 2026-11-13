"""Verify an audit log directory, or create an audit key.

  audit_verify.py verify --log-dir D --key-dir K   exit 0 clean, 1 broken chain, 2 clean live chain with .broken files
  audit_verify.py keygen --key-dir K [--if-absent] prints the new key id only, never key bytes
"""
import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))  # run as a script
from synapse.audit.keys import KeyRing, keygen
from synapse.audit.verify import verify_dir


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    v = sub.add_parser("verify")
    v.add_argument("--log-dir", required=True, type=Path)
    v.add_argument("--key-dir", required=True, type=Path)
    k = sub.add_parser("keygen")
    k.add_argument("--key-dir", required=True, type=Path)
    k.add_argument("--if-absent", action="store_true")
    args = ap.parse_args(argv)
    if args.cmd == "keygen":
        print(keygen(args.key_dir, if_absent=args.if_absent))
        return 0
    try:
        rep = verify_dir(args.log_dir, KeyRing(args.key_dir))
    except ValueError as e:  # a missing or loose key folder: the message names the folder, never a key
        print(f"error {e}", file=sys.stderr)
        return 1
    if not rep.ok:
        e = rep.error
        print(f"broken {e.code} {e.file}:{e.line} seq={e.seq}")
        return 1
    print(f"ok rows={rep.rows} segments={rep.segments}")
    if rep.broken_files:
        print("set aside " + " ".join(rep.broken_files))
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
