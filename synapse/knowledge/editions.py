"""The host's own table of editions, read from the document folders (approved, bank and withdrawn): which document replaced which, and from when.

A provider's dates are checked against it and never trusted over it (contract v0.4 E16). A replaced edition is one whose front matter names a successor
(superseded_by), or whose withdrawal sidecar does (a console edition). Read-only. A folder that cannot be read fails closed: a set that is not known
is never taken for an empty one."""
import logging
import time
from dataclasses import dataclass

from synapse.knowledge import passages
from synapse.knowledge.docstore import DocStore
from synapse.knowledge.ground.mapping import Unavailable

log = logging.getLogger("synapse.knowledge")
TTL_S = 5.0   # how stale the table may be: a new edition is seen by a search within this


@dataclass(frozen=True)
class Edition:
    id: str
    effective: str   # UTC date, YYYY-MM-DD
    superseded_by: str | None = None
    valid_until: str | None = None   # the successor's effective date (exclusive end), None when current or the successor is unknown


class EditionTable:
    def __init__(self, store: DocStore, clock=time.monotonic, ttl_s: float = TTL_S):
        self.store, self.clock, self.ttl_s = store, clock, ttl_s
        self._table: dict[str, Edition] = {}
        self._at = float("-inf")
        self._meta: dict = {}   # path -> ((mtime_ns, size), front matter): a file is read again only when it changed

    def _front(self, path) -> dict:
        st = path.stat()
        sig = (st.st_mtime_ns, st.st_size)
        if (hit := self._meta.get(path)) and hit[0] == sig:
            return hit[1]
        meta = passages.parse(path)[0]
        self._meta[path] = (sig, meta)
        return meta

    def _scan(self) -> dict[str, Edition]:
        raw: dict[str, tuple[str, str | None]] = {}
        for root in (self.store.approved, self.store.bank, self.store.withdrawn):
            if not root.is_dir():
                continue
            for path in passages.document_paths(root):
                try:
                    meta = self._front(path)
                except (ValueError, UnicodeDecodeError):
                    log.error("edition table skips an unreadable document id=%s", path.stem)
                    continue
                by = meta.get("superseded_by") or (self.store.withdrawal(path.stem)["superseded_by"] if root == self.store.withdrawn else None)
                raw.setdefault(path.stem, (meta["effective_date"], by or None))
        return {id: Edition(id, eff, by, raw[by][0] if by in raw else None) for id, (eff, by) in raw.items()}

    def fresh(self) -> dict[str, Edition]:
        if self.clock() - self._at >= self.ttl_s:
            try:
                try:
                    self._table = self._scan()
                except FileNotFoundError:   # a withdraw moved a file between the listing and the read: list again, once
                    self._table = self._scan()
            except OSError:
                self._at = float("-inf")
                raise Unavailable("editions_unreadable") from None
            self._at = self.clock()
        return self._table

    def get(self, doc_id: str) -> Edition | None:
        return self.fresh().get(doc_id)

    def superseded_ids(self) -> frozenset[str]:
        return frozenset(i for i, e in self.fresh().items() if e.superseded_by and not self.store.is_purged(i))   # a purged edition is withdrawn (engine.withdrawn), never a past text

    def lineage_of(self, ids) -> list[Edition]:
        """Every edition connected to these by a replacement, in either direction."""
        table, found, todo = self.fresh(), set(), list(ids)
        while todo:
            if (i := todo.pop()) in found or i not in table:
                continue
            found.add(i)
            todo += [table[i].superseded_by or "", *(e.id for e in table.values() if e.superseded_by == i)]
        return [table[i] for i in found]

    def lineage_ids(self) -> frozenset[str]:
        """Every edition that replaced one or was replaced: the ones that have a period to be chosen by (E21)."""
        return frozenset(i for e in self.fresh().values() if e.superseded_by for i in (e.id, e.superseded_by))
