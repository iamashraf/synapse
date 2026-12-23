"""The host's approved documents as evidence is checked against them (ground/evidence.py): the body a provider was sent, folded, and the document's tags."""
import logging
from collections import OrderedDict

from synapse.knowledge.docstore import DocStore
from synapse.knowledge.ground.evidence import ApprovedDoc
from synapse.knowledge.ground.ingest_wire import WireError, body_of
from synapse.knowledge.ground.mapping import fold

log = logging.getLogger("synapse.knowledge")


class ApprovedTexts:
    """A lookup from a document id to its ApprovedDoc: None for a draft, a withdrawn or an unknown id, or one that cannot be read. A file is read again only
    when its size or time changes; the most recent `max_docs` stay in memory, so a search costs one stat per evidence item."""

    def __init__(self, store: DocStore, max_docs: int = 64):
        self.store, self.max_docs = store, max_docs
        self._cache: OrderedDict[str, tuple[tuple[int, int], ApprovedDoc]] = OrderedDict()

    def __call__(self, doc_id: str) -> ApprovedDoc | None:
        path = self.store.approved_file(doc_id)
        try:
            stat = path.stat() if path else None
        except OSError:
            stat = None
        if stat is None:
            self._cache.pop(doc_id, None)
            return None
        sig = (stat.st_mtime_ns, stat.st_size)
        if (hit := self._cache.get(doc_id)) and hit[0] == sig:
            self._cache.move_to_end(doc_id)
            return hit[1]
        try:
            doc = ApprovedDoc(fold(body_of(path.read_text(encoding="utf-8"))), frozenset(self.store.get(doc_id)["tags"]))
        except (OSError, ValueError, UnicodeDecodeError, WireError, KeyError):   # DocRefused is a ValueError
            log.error("approved document unreadable id=%s", doc_id)
            return None
        self._cache[doc_id] = (sig, doc)
        while len(self._cache) > self.max_docs:
            self._cache.popitem(last=False)
        return doc
