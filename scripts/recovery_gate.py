"""Host recovery gate CLI: serve the mTLS API, inject a demo failure, clear a hold.

  recovery_gate.py serve [--port 8731] [--dry-run] [--max-swap-gb 6]   needs STACK_MTLS=1; --dry-run runs the precheck only, never a recreate
  recovery_gate.py inject <service>                  podman stop of an allow-listed service only
  recovery_gate.py clear <service>                   lifts the hold the gate put on a service
See docs/ops/recovery-gate.md.
"""
import argparse
import functools
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))  # run as a script
from synapse.recovery import execute  # noqa: E402
from synapse.recovery.health import CONTAINER, _container, _json, _run  # noqa: E402
from synapse.recovery.policy import ALLOWED, SWAP_MAX_GB, PolicyState  # noqa: E402
from synapse.recovery.server import Deps, make_server, open_chain  # noqa: E402

REPO = Path(__file__).resolve().parent.parent
PORT = 8731
SWAP_FLOOR_GB, SWAP_CEIL_GB = 1.0, 10.0


class SubprocessRunner:
    """argv lists only, never a shell; a timeout kills the whole process group and raises TimeoutExpired for the caller to handle."""

    def __init__(self, cwd: Path):
        self.cwd = cwd

    def run(self, argv: list[str], timeout: float, env=None, pass_fds=(), err: list[str] | None = None) -> tuple[int, str]:
        # A new session, so a timeout reaches stack.sh's podman and compose grandchildren too.
        p = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, cwd=self.cwd, env=env,
                             pass_fds=pass_fds, start_new_session=True)
        try:
            out, errout = p.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            os.killpg(p.pid, signal.SIGKILL)
            # A holdout in another session may keep the pipes open for ever: close them rather than wait for EOF.
            p.stdout.close()
            p.stderr.close()
            try:
                p.wait(timeout=5)
            except subprocess.TimeoutExpired:
                pass
            raise
        tail = next((x.strip() for x in reversed(errout.splitlines()) if x.strip()), "")
        if err is not None and tail:
            err.append(tail)
        return p.returncode, out


COMPOSE_DIR_LABEL = "com.docker.compose.project.working_dir"


def _labels(item: dict) -> dict:
    labels = item.get("Labels")
    return labels if isinstance(labels, dict) else {}


def _root_owns_live_stack(runner, root: Path) -> str | None:
    """None when every live synapse container was composed from this root; else why not. stack.sh composes `-f <root>/deploy/compose.yaml`."""
    listed = _json(_run(runner, ["podman", "ps", "-a", "--format", "json"]))
    dirs = {str(_labels(i).get(COMPOSE_DIR_LABEL, "")) for i in listed if isinstance(i, dict)
            for n in i.get("Names") or [] if CONTAINER.match(n)} if isinstance(listed, list) else set()
    own = {str(root.resolve()), str((root / "deploy").resolve())}
    if dirs and all(d and str(Path(d).resolve()) in own for d in dirs):
        return None
    found = ", ".join(sorted(dirs)) or "no live synapse container"
    return f"stack root {root} does not own the live stack (compose working dir: {found}); a recreate from here would use the wrong .env, certificates and secrets"


def _compose_unreachable(runner, pinned) -> str | None:
    """None when `podman compose ls` works in the environment a recreate gets; else the failure class. Dry-run never reaches compose, so only this proves it."""
    err: list[str] = []
    try:
        code, _ = runner.run(["podman", "compose", "ls"], execute.PRECHECK_TIMEOUT_S, env=execute.stack_env(pinned), err=err)
    except subprocess.TimeoutExpired:
        why = f"timed out after {execute.PRECHECK_TIMEOUT_S:g} s"
    except OSError:
        why = "podman could not run"
    else:
        if code == 0:
            return None
        why = execute.describe_failure(code, err)
    return f"podman compose is not reachable from the gate's environment ({why}); a recreate would fail the same way"


def serve(args, environ, runner, root, serve_forever) -> int:
    if not SWAP_FLOOR_GB <= args.max_swap_gb <= SWAP_CEIL_GB:  # also false for nan
        print(f"--max-swap-gb must be between {SWAP_FLOOR_GB:g} and {SWAP_CEIL_GB:g}, got {args.max_swap_gb}", file=sys.stderr)
        return 2
    try:
        pinned = execute.pinned_flags(environ)
    except ValueError as e:
        print(e, file=sys.stderr)
        return 2
    if why := _root_owns_live_stack(runner, root):
        print(why, file=sys.stderr)
        return 2
    rec = root / "results/stack/recovery"
    # stack.sh remembers choices on recreate and precheck; the gate works on a copy so it never rewrites the owner's.
    choices = rec / "choices"
    own = (Path(environ.get("STACK_CHOICE_DIR") or root / "results/stack"), choices)
    try:
        execute.snapshot_choices(*own)
    except ValueError as e:
        print(e, file=sys.stderr)
        return 2
    pinned = {**pinned, "STACK_CHOICE_DIR": str(choices)}
    if why := _compose_unreachable(runner, pinned):
        print(why, file=sys.stderr)
        return 2
    pki = Path(environ.get("SYNAPSE_PKI_DIR") or root / ".pki")
    state = rec / "state.json"
    deps = Deps(runner=runner, clock=time.time, state_path=state, stop_file=rec / "STOP",
                chain=open_chain(rec),
                recover=functools.partial(execute.recover, runner, lock_path=rec / "lock", pinned_env=pinned, clock=time.monotonic,
                                          state_path=state, choices=own),
                dry_run=args.dry_run, max_swap_gb=args.max_swap_gb, mono=time.monotonic)
    serve_forever(make_server(pki / "live/recovery-server", args.port, deps))
    return 0


def main(argv=None, *, environ=os.environ, runner=None, root: Path = REPO, serve_forever=lambda s: s.serve_forever()) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("serve")
    s.add_argument("--port", type=int, default=PORT)
    s.add_argument("--dry-run", action="store_true")
    s.add_argument("--max-swap-gb", type=float, default=SWAP_MAX_GB)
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
        with PolicyState.locked(root / "results/stack/recovery/state.json") as st:
            st.clear(args.service)
        return 0
    code, _ = runner.run(["podman", "stop", _container(args.service)], 60.0)
    return 0 if code == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
