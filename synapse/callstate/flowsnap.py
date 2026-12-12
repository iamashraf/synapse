"""A verified, in-memory copy of flows/ for call-state: load once, serve from memory, reload only when the files change
and the whole set verifies. A bad edit keeps the last verified copy of the same version serving; it never falls back
to another version. With no verified copy at all (a cold start with bad files) every line is unavailable."""
import hashlib
import logging
import os
import tempfile
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from synapse.flow import lines, loader, store
from synapse.flow.lock import TIMEOUT, LockTimeout, flow_lock
from synapse.flow.lines import LineUnavailable, Resolved

FLOWS_LOCK_WAIT = 2.0  # seconds a new call waits for the flows lock before serving the old set
RELOAD_WAIT = TIMEOUT  # the staff reload is the staff's own request: it may wait the full lock timeout

Audit = Callable[[str, str, str], None]  # (action, outcome, reason)
log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Snapshot:
    head: str  # the audit chain head the set was verified against
    default: str
    lines: dict[str, tuple[str, Resolved]]  # line id -> (exposure, its pinned version, validated)
    numbers: dict[str, str] = field(default_factory=dict)  # dialed number -> line id, public lines only
    active: dict[str, tuple[str, str, object]] = field(default_factory=dict)  # flow -> (version, sha256, doc): call targets


def load(root: Path) -> Snapshot | None:
    """Verify the whole of flows/ once: registry hashes, every active version, every bound line, the audit chain.
    None when anything fails. Reads under the shared flows lock, so a publish in progress is never half read."""
    try:
        with flow_lock(root, shared=True):
            head = store.verify_audit(root)
            reg = store.load_registry(root)  # hash-checks every version, re-validates every active one
            ep = lines._read_entrypoints(root)
            found = {k: (v.exposure, lines.resolve_line(k, test=True, root=root))
                     for k, v in ep.lines.items()}
            active = {}
            for flow, entry in reg.flows.items():
                if (ver := store._active(entry)) is not None:
                    doc = store._read_checked(root, flow, ver, entry.versions[ver])[0]
                    active[flow] = (ver, loader.sha256(doc), doc)
            return Snapshot(head, ep.default, found, {lines.norm(v.number): k for k, v in ep.lines.items() if v.number and v.exposure == "public"},
                            active)
    except Exception as e:  # any fault in the files means "not verified"; the log says which
        log.warning("flows/ not verified: %s: %s", type(e).__name__, str(e)[:200])
        return None


def _files(root: Path) -> list[Path]:
    return [root / store.ENTRYPOINTS, root / "registry.json", root / "audit.jsonl", *sorted([*root.glob("*/v*.yaml"), *root.glob("*/v*.json")])]


def set_sha(root: Path) -> str:
    """sha256 over the relative names and bytes of the file set (never the lock file)."""
    h = hashlib.sha256()
    for p in sorted(_files(root)):
        try:
            data = p.read_bytes()
        except OSError:
            continue
        h.update(p.relative_to(root).as_posix().encode() + b"\0" + data + b"\0")
    return h.hexdigest()


def _stamp(root: Path) -> tuple:
    """Size and mtime of every file the set is made of. Not a read: a stat per file."""
    out = []
    for p in _files(root):
        try:
            st = os.stat(p)
            out.append((p.name, st.st_size, st.st_mtime_ns))
        except OSError:
            out.append((p.name, None, None))
    return tuple(out)


class Flows:
    def __init__(self, root: Path, audit: Audit):
        self.root, self._audit = root, audit
        self._kick = threading.Lock()  # one background reload at a time
        self._mutex = threading.Lock()  # in-process: stamp, read, verify and adopt are one step, so an older set cannot overwrite a newer
        self._stamp = _stamp(root)
        try:
            self.snapshot, self._sha = self._attempt()
        except LockTimeout:  # a publish holds the lock at start: no verified flow yet, and the next check retries
            self.snapshot, self._sha, self._stamp = None, "", None
            audit("flow_store", "refused", "lock busy")
        self._verified = self.snapshot is not None
        if self.snapshot:
            audit("flow_store", "loaded", self.snapshot.head)

    def _attempt(self, wait: float = RELOAD_WAIT) -> tuple[Snapshot | None, str]:
        """Read every file's bytes once, under one shared lock, into a private copy; hash that copy and verify that
        same copy. The hash therefore names exactly the set that is served, whatever a writer does afterwards
        (the lock does not reach across the ro VM mount, so it cannot be what guarantees this)."""
        with tempfile.TemporaryDirectory(prefix="flows-") as tmp:
            copy = Path(tmp)
            with flow_lock(self.root, shared=True, timeout=wait):
                for p in _files(self.root):
                    try:
                        data = p.read_bytes()
                    except OSError:
                        continue
                    dest = copy / p.relative_to(self.root)
                    dest.parent.mkdir(exist_ok=True)
                    dest.write_bytes(data)
            return load(copy), set_sha(copy)

    def _reload(self, wait: float) -> bool:
        try:
            fresh, sha = self._attempt(wait)
        except LockTimeout:
            self._stamp = None  # never equal to a real stamp: the next check tries again
            self._verified = False  # the last verified copy keeps serving
            self._audit("flow_store", "refused", "lock busy")
            return False
        if fresh is None:
            self._verified = False
            self._audit("flow_store", "refused", "integrity")  # the last verified copy keeps serving
            return False
        self.snapshot, self._sha, self._verified = fresh, sha, True
        self._audit("flow_store", "loaded", fresh.head)
        return True

    def check_reload(self) -> None:
        if not self._mutex.acquire(timeout=FLOWS_LOCK_WAIT):  # a reload is running and slow: serve what is adopted, try next call
            return
        try:
            stamp = _stamp(self.root)  # taken before the read: a write during it changes the next stamp
            if stamp == self._stamp:
                return
            self._stamp = stamp  # a set that fails is tried again only when it changes again
            self._reload(FLOWS_LOCK_WAIT)
        finally:
            self._mutex.release()

    def kick_reload(self) -> None:
        """The call path's check: one stat per file, never a wait. A changed set is read and verified on a thread (a publish
        from the console waits for reload_now instead) and the call serves the set adopted so far."""
        if _stamp(self.root) == self._stamp or not self._kick.acquire(blocking=False):
            return

        def run():
            try:
                self.check_reload()
            finally:
                self._kick.release()
        threading.Thread(target=run, name="flows-reload", daemon=True).start()

    def reload_now(self) -> bool:
        """Re-verify by content, not by stat: only a set whose hash differs from the adopted one is loaded."""
        with self._mutex:
            self._stamp = _stamp(self.root)
            if self._verified and set_sha(self.root) == self._sha:
                return True
            return self._reload(RELOAD_WAIT)

    def adopted(self) -> dict:
        snap = self.snapshot
        found = {k: {"flow": r.flow, "version": r.version, "sha256": r.sha256, "exposure": exp}
                 for k, (exp, r) in snap.lines.items()} if snap else {}
        return {"verified": self._verified, "set_sha": self._sha, "head": snap.head if snap else None, "lines": found}

    def line_for_number(self, number: str) -> str | None:
        """The public line a dialed number belongs to, from memory; None for unknown, unbound and test-only alike."""
        snap = self.snapshot
        return snap.numbers.get(lines.norm(number)) if snap else None

    def active(self, flow: str):
        """(version, sha256, doc) of the flow's active version in the verified set, or None: a call step's target."""
        snap = self.snapshot
        return snap.active.get(flow) if snap else None

    def resolve(self, line_id: str | None, test: bool) -> Resolved:
        """The same answer as lines.resolve_line, from memory. One message for unknown, unbound and test-only."""
        snap = self.snapshot
        if snap is None:
            raise LineUnavailable("no verified flow")
        name = snap.default if line_id is None else line_id
        found = snap.lines.get(name)
        if found is None or (found[0] == "test_only" and not test):
            raise LineUnavailable(lines.UNAVAILABLE)
        return found[1]
