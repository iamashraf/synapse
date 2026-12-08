"""In-memory passage index: SQLite FTS5 keyword search and brute-force cosine vectors, both behind an audience filter."""
import functools
import hashlib
import re
import sqlite3
import threading
from typing import TYPE_CHECKING

import numpy as np

from synapse.knowledge.passages import SHARED, Passage

if TYPE_CHECKING:
    from synapse.knowledge.embed import Embedder
    from synapse.knowledge.vectorcache import VectorCache

TIER_AUDIENCES = {"unverified": ("public",), "verified": ("public", "verified")}
STOPWORDS = frozenset(
    "a an and are at be can do does for from get have how i if in is it me my of on or the there this to what when where which will with you your".split()
)


def match_expression(query: str) -> str:
    """Caller text as an FTS5 OR of quoted words. \\w+ cannot contain a quote, so no FTS5 syntax survives."""
    words = [w for w in re.findall(r"\w+", query.lower()) if w not in STOPWORDS]
    return " OR ".join(f'"{w}"' for w in words)


def _audiences(tier: str) -> tuple[str, ...]:
    if tier not in TIER_AUDIENCES:
        raise ValueError(f"unknown tier: {tier!r}")
    return TIER_AUDIENCES[tier]


def passage_text(p: Passage) -> str:
    """What a passage is embedded and keyword-indexed as; the vector cache keys on it too."""
    return f"{p.heading_path}\n{p.text}"


def rrf(lists: list[list[tuple[Passage, float]]], k: int = 60) -> list[tuple[Passage, float]]:
    """Reciprocal rank fusion: sum of 1 / (k + rank) over the lists, ranks from 1."""
    scores: dict[str, float] = {}
    by_id: dict[str, Passage] = {}
    for ranked in lists:
        for rank, (p, _) in enumerate(ranked, 1):
            scores[p.passage_id] = scores.get(p.passage_id, 0.0) + 1 / (k + rank)
            by_id[p.passage_id] = p
    return [(by_id[pid], s) for pid, s in sorted(scores.items(), key=lambda kv: -kv[1])]


class Index:
    def __init__(self, db: sqlite3.Connection, passages: list[Passage], embedder: "Embedder | None" = None,
                 cache: "VectorCache | None" = None):
        self._cache = cache
        self._db = db
        self._passages = passages
        self._lock = threading.Lock()
        self._embedder = embedder
        self._matrix: np.ndarray | None = None
        if embedder is not None:
            rows = db.execute("SELECT rowid, v FROM vec ORDER BY rowid").fetchall()
            self._matrix = np.vstack([np.frombuffer(v, dtype=np.float32) for _, v in rows]) if rows else np.empty((0, 0), np.float32)
            self._audience = np.array([p.audience for p in passages])
            self._scope = np.array([p.scope for p in passages])

    @classmethod
    def build(cls, passages: list[Passage], embedder: "Embedder | None" = None,
              cache: "VectorCache | None" = None) -> "Index":
        """With `cache`, only passages whose text it does not hold are embedded, and it then holds exactly these passages."""
        texts = [passage_text(p) for p in passages]
        cache = cache if embedder is not None else None
        vectors = None if embedder is None else cache.vectors(texts, embedder.embed) if cache else embedder.embed(texts)   # passages get no instruction
        index = cls._load(list(passages), vectors, embedder, cache)
        if cache:
            cache.keep(texts, vectors)
        return index

    @classmethod
    def _load(cls, passages: list[Passage], vectors, embedder, cache: "VectorCache | None" = None) -> "Index":
        db = sqlite3.connect(":memory:", check_same_thread=False)
        db.execute("CREATE VIRTUAL TABLE fts USING fts5(body, audience UNINDEXED, scope UNINDEXED)")
        db.executemany(
            "INSERT INTO fts(rowid, body, audience, scope) VALUES (?, ?, ?, ?)",
            [(i, passage_text(p), p.audience, p.scope) for i, p in enumerate(passages)],
        )
        if embedder is not None:
            db.execute("CREATE TABLE vec(rowid INTEGER PRIMARY KEY, v BLOB NOT NULL)")
            db.executemany("INSERT INTO vec(rowid, v) VALUES (?, ?)",
                           [(i, np.asarray(v, dtype=np.float32).tobytes()) for i, v in enumerate(vectors)])
        return cls(db, passages, embedder, cache)

    def without(self, doc_id: str) -> "Index":
        """A new index minus one document's passages, from the stored vectors: no embedding and no file read, so it cannot fail
        the way a rebuild can (a withdraw whose rollback failed). This index is left as it is."""
        keep = [i for i, p in enumerate(self._passages) if p.doc_id != doc_id]
        vectors = None if self._matrix is None else self._matrix[keep]
        passages = [self._passages[i] for i in keep]
        index = Index._load(passages, vectors, self._embedder, self._cache)
        if self._cache and vectors is not None:
            self._cache.keep([passage_text(p) for p in passages], vectors)   # the dropped document's vectors go too
        return index

    def __len__(self) -> int:
        return len(self._passages)

    @property
    def passages(self) -> list[Passage]:
        return self._passages

    @functools.cached_property   # an index is replaced on a change, never edited
    def version(self) -> str:
        h = hashlib.sha256()
        for p in self._passages:
            h.update(f"{p.passage_id}\0{p.audience}\0{p.scope}\0{passage_text(p)}\0".encode())
        return h.hexdigest()

    def search(self, query: str, tier: str, tag=None, scope: str = SHARED, top_k: int = 3, method: str | None = None,
               min_score: float | None = None):
        from synapse.knowledge import search   # it imports this module
        return search.search(self, query, tier, tag, scope, top_k, method, min_score)

    def embed_query(self, query: str, instruct: bool = True) -> np.ndarray:
        if self._embedder is None:
            raise RuntimeError("index was built without an embedder")
        return self._embedder.embed([query], query=instruct)[0]

    def vector(self, query: str, tier: str, n: int = 50, instruct: bool = True,
               qvec: np.ndarray | None = None, scope: str = SHARED) -> list[tuple[Passage, float]]:
        """qvec is the query's embedding when the caller already has it (one embedding per search)."""
        if self._embedder is None:
            raise RuntimeError("index was built without an embedder")
        if not len(self._passages):
            return []
        if scope not in self._scope:   # an unknown label sees shared only
            scope = SHARED
        allowed = np.isin(self._audience, _audiences(tier)) & np.isin(self._scope, (SHARED, scope))
        q = qvec if qvec is not None else self.embed_query(query, instruct)
        scores = self._matrix @ q
        scores = np.where(allowed, scores, -np.inf)   # the audience and scope mask applies before the top-n cut
        order = np.argsort(-scores, kind="stable")[:n]
        return [(self._passages[i], float(scores[i])) for i in order if allowed[i]]

    def fused(self, query: str, tier: str, n: int = 50, k: int = 60, instruct: bool = True,
              qvec: np.ndarray | None = None, scope: str = SHARED) -> list[tuple[Passage, float]]:
        if self._embedder is None:
            raise RuntimeError("index was built without an embedder")
        return rrf([self.keyword(query, tier, n, scope), self.vector(query, tier, n, instruct, qvec, scope)], k)

    def keyword(self, query: str, tier: str, n: int = 50, scope: str = SHARED) -> list[tuple[Passage, float]]:
        audiences = _audiences(tier)
        expression = match_expression(query)
        if not expression:
            return []
        sql = (f"SELECT rowid, -bm25(fts) FROM fts WHERE fts MATCH ? AND audience IN ({', '.join('?' * len(audiences))}) "
               "AND scope IN (?, ?) ORDER BY bm25(fts) LIMIT ?")
        with self._lock:
            rows = self._db.execute(sql, (expression, *audiences, SHARED, scope, n)).fetchall()
        return [(self._passages[rowid], score) for rowid, score in rows]

