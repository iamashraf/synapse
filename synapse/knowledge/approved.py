"""The host's approved documents as evidence is checked against them (ground/evidence.py): the body a provider was sent, folded, and the document's tags,
audience and scope."""
import logging
import threading
from collections import OrderedDict

from synapse.knowledge import passages
from synapse.knowledge.docstore import DocStore
from synapse.knowledge.ground.evidence import ApprovedDoc
from synapse.knowledge.ground.ingest_wire import WireError, body_of

log = logging.getLogger("synapse.knowledge")


class ApprovedTexts:
    """A lookup from a document id to its ApprovedDoc: None for a draft, a plainly withdrawn or an unknown id, or one that cannot be read. A file is read again only
    when its size or time changes; the most recent `max_docs` stay in memory, so a lookup costs one stat. It reads files: the router calls it off the event
    loop, so more than one thread may be in it."""

    def __init__(self, store: DocStore, max_docs: int = 64):
        self.store, self.max_docs = store, max_docs
        self._cache: OrderedDict[str, tuple[tuple[int, int], ApprovedDoc]] = OrderedDict()
        self._lock = threading.Lock()
        store.purge_hooks.append(self.forget)

    def forget(self, doc_id: str) -> None:
        """Let go of a document's text: it was purged."""
        with self._lock:
            self._cache.pop(doc_id, None)

    def __call__(self, doc_id: str) -> ApprovedDoc | None:
        path = self.store.approved_file(doc_id) or self.store.superseded_file(doc_id)   # a replaced edition is still approved text, for a past-period answer
        try:
            stat = path.stat() if path else None
        except OSError:
            stat = None
        with self._lock:
            if stat is None:
                self._cache.pop(doc_id, None)
                return None
            sig = (stat.st_mtime_ns, stat.st_size)
            if (hit := self._cache.get(doc_id)) and hit[0] == sig:
                self._cache.move_to_end(doc_id)
                return hit[1]
        try:
            meta = passages.parse(path)[0]
            doc = ApprovedDoc.from_body(body_of(path.read_text(encoding="utf-8")), frozenset(meta.get("tags", "").replace(",", " ").split()), meta["audience"],
                                       meta.get("scope", passages.SHARED))
        except (OSError, ValueError, UnicodeDecodeError, WireError, KeyError):
            log.error("approved document unreadable id=%s", doc_id)
            return None
        with self._lock:
            self._cache[doc_id] = (sig, doc)
            while len(self._cache) > self.max_docs:
                self._cache.popitem(last=False)
        return doc
