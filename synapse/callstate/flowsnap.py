"""A verified, in-memory copy of flows/ for call-state: load once, serve from memory, reload only when the files change
and the whole set verifies. A bad edit keeps the last verified copy of the same version serving; it never falls back
to another version. With no verified copy at all (a cold start with bad files) every line is unavailable."""
import os
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from synapse.flow import lines, store
from synapse.flow.lines import LineUnavailable, Resolved
from synapse.prompts.registry import PROMPTS_ROOT

Audit = Callable[[str, str, str], None]  # (action, outcome, reason)


@dataclass(frozen=True)
class Snapshot:
    head: str  # the audit chain head the set was verified against
    default: str
    lines: dict[str, tuple[str, Resolved]]  # line id -> (exposure, its pinned version, validated)


def load(root: Path, prompts_root: Path = PROMPTS_ROOT) -> Snapshot | None:
    """Verify the whole of flows/ once: registry hashes, every active version, every bound line, the audit chain.
    None when anything fails."""
    try:
        head = store.verify_audit(root)
        store.load_registry(root, prompts_root=prompts_root)  # hash-checks every version, re-validates every active one
        ep = lines._read_entrypoints(root)
        found = {k: (v.exposure, lines.resolve_line(k, test=True, root=root, prompts_root=prompts_root))
                 for k, v in ep.lines.items()}
        return Snapshot(head, ep.default, found)
    except Exception:  # any fault in the files means "not verified"; the reason is in the flow CLI, not here
        return None


def _stamp(root: Path) -> tuple:
    """Size and mtime of every file the set is made of. Not a read: a stat per file."""
    names = [root / store.ENTRYPOINTS, root / "registry.json", root / "audit.jsonl", *sorted(root.glob("*/v*.yaml"))]
    out = []
    for p in names:
        try:
            st = os.stat(p)
            out.append((p.name, st.st_size, st.st_mtime_ns))
        except OSError:
            out.append((p.name, None, None))
    return tuple(out)


class Flows:
    def __init__(self, root: Path, prompts_root: Path, audit: Audit):
        self.root, self.prompts_root, self._audit = root, prompts_root, audit
        self._stamp = _stamp(root)
        self.snapshot = load(root, prompts_root)
        if self.snapshot:
            audit("flow_store", "loaded", self.snapshot.head)

    def check_reload(self) -> None:
        stamp = _stamp(self.root)
        if stamp == self._stamp:
            return
        self._stamp = stamp  # a set that fails is tried again only when it changes again
        fresh = load(self.root, self.prompts_root)
        if fresh is None:
            self._audit("flow_store", "refused", "integrity")  # the last verified copy keeps serving
            return
        self.snapshot = fresh
        self._audit("flow_store", "loaded", fresh.head)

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
