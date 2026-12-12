"""Local certificate engine CLI: init, new-ca, renew, check, status, watch. Prints names, paths and dates; never key material.

Run with the project environment: .venv/bin/python scripts/pki.py renew   (needs `uv sync --locked --group pki`).
The root is $SYNAPSE_PKI_DIR, default <repo>/.pki: ca/ holds the CA, live/<identity>-<role>/ the tls.key, tls.crt, ca.crt a service mounts.
"""
import argparse
import os
import subprocess
import sys
import time
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))  # run as a script
if __name__ == "__main__":
    # Script path only, and BEFORE the first synapse.pki import below: spec reads SYNAPSE_PKI_LEAF_HOURS at import. Importing scripts.pki never applies the file.
    from synapse.pki.leafhours import apply_to_env

    try:
        apply_to_env(Path(os.environ.get("SYNAPSE_PKI_DIR") or Path(__file__).resolve().parent.parent / ".pki"), os.environ)
    except ValueError as e:
        sys.exit(str(e))
from synapse.pki.leafhours import record_env  # noqa: E402
from synapse.pki.local_ca import CAExistsError, LocalCA  # noqa: E402
from synapse.pki.spec import CA_ROLL_BEFORE, IDENTITIES  # noqa: E402
from synapse.pki.store import expiry, issuer_key_id, make_private_dir, needs_renewal, write_identity  # noqa: E402

REPO = Path(__file__).resolve().parent.parent
PHASE_TWO_DEADLINE_DAYS = 7
WATCH_WAKE_SECONDS = 60


def pki_root() -> Path:
    return Path(os.environ.get("SYNAPSE_PKI_DIR") or REPO / ".pki")


def folders() -> list[tuple[str, str, str]]:
    return [(f"{s.name}-{r}", s.name, r) for s in IDENTITIES.values() for r in ("server", "client") if getattr(s, r)]


def iso(t: datetime) -> str:
    return t.strftime("%Y-%m-%dT%H:%M:%SZ")


def hours_left(t: datetime, now: datetime) -> int:
    return int((t - now).total_seconds() // 3600)


def init(root: Path, now: datetime, if_absent: bool) -> int:
    try:
        LocalCA.create(root / "ca", now)
    except CAExistsError as e:
        if if_absent:
            return 0
        print(f"{e}; use renew")
        return 1
    print(f"created CA at {root / 'ca'}")
    return 0


def new_ca(root: Path, now: datetime) -> int:
    """CA rotation, step 1: a new name-constrained CA and every leaf in a NEW root. Refuses a root that already holds anything."""
    if root.exists() and any(root.iterdir()):
        print(f"{root} is not empty; new-ca needs a fresh SYNAPSE_PKI_DIR (it never touches an existing PKI)")
        return 1
    make_private_dir(root)
    return init(root, now, False) or renew(root, now)


def renew(root: Path, now: datetime, *, force: bool = False, switch: bool = False) -> int:
    live = root / "live"
    if not (root / "ca" / "ca.key").exists():
        print(f"no CA at {root / 'ca'}; run init")
        return 1
    ca = LocalCA.load(root / "ca")
    try:
        if switch:
            ca = ca.switch_issuer(now)
            print("issuer switched to the next CA")
        elif ca.not_after - now < CA_ROLL_BEFORE and not ca.has_next:
            ca.prepare_next(now)
            print("next CA prepared; run `synapse rotate ca` to make it the issuer")
        import certifi
        public = Path(certifi.where()).read_bytes()
        bundle = ca.bundle_pem(now)
        for folder, name, role in folders():
            current = (live / folder / "ca.crt")
            if not (force or needs_renewal(live, folder, now) or issuer_key_id(live, folder) != ca.key_id
                    or not current.exists() or current.read_bytes() != bundle):
                continue
            spec = IDENTITIES[name]
            issued = ca.issue(spec, role, now)
            write_identity(live, folder, issued, trust_extra=public if spec.public_trust else None)
            print(f"renewed {folder} expires {iso(issued.not_after)}")
    except ValueError as e:
        print(f"renew failed: {e}")
        return 1
    return 0


def problems(root: Path, now: datetime, min_hours: float) -> list[str]:
    live = root / "live"
    if not (root / "ca" / "ca.crt").exists():
        return [f"ca missing at {root / 'ca'}"]
    out = []
    ca = LocalCA.load(root / "ca")
    if ca.not_after - now < timedelta(hours=min_hours):
        out.append(f"ca expires {iso(ca.not_after)}")
    if ca.has_next and ca.not_after - now < timedelta(days=PHASE_TWO_DEADLINE_DAYS):
        out.append(f"ca expires {iso(ca.not_after)} and the next CA is not the issuer yet; run `synapse rotate ca` (a stack restart alone does not switch it)")
    have = expiry(live)
    for folder, _, _ in folders():
        if folder not in have:
            out.append(f"{folder} missing")
        elif have[folder] - now < timedelta(hours=min_hours):
            out.append(f"{folder} expires {iso(have[folder])}")
    return out


def check(root: Path, now: datetime, min_hours: float) -> int:
    found = problems(root, now, min_hours)
    for line in found:
        print(line)
    return 1 if found else 0


def status(root: Path, now: datetime, min_hours: float = 1) -> int:
    if (root / "ca" / "ca.crt").exists():
        ca = LocalCA.load(root / "ca")
        print(f"ca expires {iso(ca.not_after)} ({hours_left(ca.not_after, now)}h left)")
    known = {f for f, _, _ in folders()}
    for folder, t in expiry(root / "live").items():
        print(f"{folder} expires {iso(t)} ({hours_left(t, now)}h left)" if folder in known
              else f"{folder} retired: no identity issues it, safe to delete")
    return 1 if problems(root, now, min_hours) else 0


def watch(root: Path, interval: float, *, now_fn: Callable[[], datetime], sleep_fn: Callable[[float], None] = time.sleep,
          iterations: int | None = None, on_renew: str | None = None) -> None:
    """Wake every minute and renew by the wall clock, so a Mac waking from sleep renews within a minute. Never switches issuer."""
    last: datetime | None = None
    n = 0
    while iterations is None or n < iterations:
        now = now_fn()
        due = last is None or (now - last).total_seconds() >= interval or any(
            needs_renewal(root / "live", f, now) for f, _, _ in folders())
        if due:
            last = now
            try:
                before = expiry(root / "live")
                renew(root, now)
                if on_renew and expiry(root / "live") != before:
                    print(f"certificates renewed; running {on_renew}", flush=True)
                    done = subprocess.run([on_renew], check=False)
                    if done.returncode:
                        print(f"{on_renew} exited {done.returncode}", flush=True)
            except Exception as e:  # one bad pass must not end the watcher; the next wake retries
                print(f"renew pass failed: {type(e).__name__}: {e}", flush=True)
        sleep_fn(WATCH_WAKE_SECONDS)
        n += 1


def main(argv: list[str] | None = None, now: datetime | None = None) -> int:
    p = argparse.ArgumentParser(prog="pki.py", description=__doc__.splitlines()[0])
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("new-ca")
    sub.add_parser("init").add_argument("--if-absent", action="store_true")
    r = sub.add_parser("renew")
    r.add_argument("--force", action="store_true")
    r.add_argument("--switch-issuer", action="store_true")
    for name in ("check", "status"):
        sub.add_parser(name).add_argument("--min-hours", type=float, default=1)
    w = sub.add_parser("watch")
    w.add_argument("--interval", type=float, required=True)
    w.add_argument("--on-renew", help="program run (no arguments) after a pass that renewed certificates: for processes that read them once")
    a = p.parse_args(argv)
    root = pki_root()
    clock = (lambda: now) if now else (lambda: datetime.now(timezone.utc))
    match a.cmd:
        case "new-ca" | "renew":
            rc = new_ca(root, clock()) if a.cmd == "new-ca" else renew(root, clock(), force=a.force, switch=a.switch_issuer)
            if rc == 0:
                record_env(root, os.environ)
            return rc
        case "init":
            return init(root, clock(), a.if_absent)
        case "check":
            return check(root, clock(), a.min_hours)
        case "status":
            return status(root, clock(), a.min_hours)
        case _:
            if (root / "ca" / "ca.key").exists():
                record_env(root, os.environ)
            try:
                watch(root, a.interval, now_fn=clock, on_renew=a.on_renew)
            except KeyboardInterrupt:
                pass
            return 0


if __name__ == "__main__":
    sys.exit(main())
