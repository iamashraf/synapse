"""Host recovery gate CLI: serve the mTLS API, inject a demo failure, clear a hold.

  recovery_gate.py serve [--port 8731] [--dry-run]   needs STACK_MTLS=1; --dry-run runs the precheck only, never a recreate
  recovery_gate.py inject <service>                  podman stop of an allow-listed service only
  recovery_gate.py clear <service>                   lifts the hold the gate put on a service
See docs/ops/recovery-gate.md.
"""
import argparse
import functools
import os
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))  # run as a script
from synapse.recovery import execute  # noqa: E402
from synapse.recovery.health import _container  # noqa: E402
from synapse.recovery.policy import ALLOWED, PolicyState  # noqa: E402
from synapse.recovery.server import Deps, make_server, open_chain  # noqa: E402

REPO = Path(__file__).resolve().parent.parent
PORT = 8731


class SubprocessRunner:
    """argv lists only, never a shell; a timeout raises TimeoutExpired for the caller to handle."""

    def __init__(self, cwd: Path):
        self.cwd = cwd

    def run(self, argv: list[str], timeout: float) -> tuple[int, str]:
        p = subprocess.run(argv, capture_output=True, text=True, timeout=timeout, cwd=self.cwd)
        return p.returncode, p.stdout


def serve(args, environ, runner, root, serve_forever) -> int:
    try:
        pinned = execute.pinned_flags(environ)
    except ValueError as e:
        print(e, file=sys.stderr)
        return 2
    rec = root / "results/stack/recovery"
    pki = Path(environ.get("SYNAPSE_PKI_DIR") or root / ".pki")
    deps = Deps(runner=runner, clock=time.time, state_path=rec / "state.json", stop_file=rec / "STOP",
                chain=open_chain(rec),
                recover=functools.partial(execute.recover, runner, lock_path=rec / "lock", pinned_env=pinned, clock=time.time),
                dry_run=args.dry_run)
    serve_forever(make_server(pki / "live/recovery-server", args.port, deps))
    return 0


def main(argv=None, *, environ=os.environ, runner=None, root: Path = REPO, serve_forever=lambda s: s.serve_forever()) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("serve")
    s.add_argument("--port", type=int, default=PORT)
    s.add_argument("--dry-run", action="store_true")
    sub.add_parser("inject").add_argument("service")
    sub.add_parser("clear").add_argument("service")
    args = ap.parse_args(argv)
    runner = runner or SubprocessRunner(root)
    if args.cmd == "serve":
        return serve(args, environ, runner, root, serve_forever)
    if args.service not in ALLOWED:
        print(f"refused: {args.service!r} is not allow-listed ({', '.join(ALLOWED)})", file=sys.stderr)
        return 2
    if args.cmd == "clear":
        PolicyState.load(root / "results/stack/recovery/state.json").clear(args.service)
        return 0
    code, _ = runner.run(["podman", "stop", _container(args.service)], 60.0)
    return 0 if code == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
