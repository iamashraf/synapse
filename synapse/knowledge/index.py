"""In-memory passage index: SQLite FTS5 keyword search and brute-force cosine vectors, both behind an audience filter.

RRF fusion idea from policy-rag (index.py), re-implemented; no code copied.
"""
import re
import sqlite3
import threading
from typing import TYPE_CHECKING

import numpy as np
from pydantic import BaseModel, ConfigDict, Field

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


class AnnParams(BaseModel):
    """Approximate-nearest-neighbour parameters (faiss). Defaults are starting values; the eval gate compares them with exact search."""
    model_config = ConfigDict(extra="forbid", frozen=True)
    nlist: int = Field(8, ge=1, le=4096)   # IVF: clusters
    nprobe: int = Field(4, ge=1, le=4096)   # IVF: clusters searched
    M: int = Field(32, ge=2, le=128)   # HNSW: links per node
    ef_construction: int = Field(200, ge=8, le=2000)
    ef_search: int = Field(64, ge=1, le=2000)


INDEX_TYPES = ("flat", "ivf", "hnsw")   # flat is the exact numpy search and the default
SEQUENTIAL_HNSW_ROWS = 5_000   # HNSW builds up to this many rows are deterministic (about 1.3 s single-threaded at dim 384, ADR 0152)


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
                 index_type: str = "flat", ann: AnnParams = AnnParams(), cache: "VectorCache | None" = None):
        if index_type not in INDEX_TYPES:
            raise ValueError(f"unknown index type: {index_type!r}")
        self._index_type, self._ann, self._ann_cache, self._cache = index_type, ann, {}, cache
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
    def build(cls, passages: list[Passage], embedder: "Embedder | None" = None, index_type: str = "flat",
              ann: AnnParams = AnnParams(), cache: "VectorCache | None" = None) -> "Index":
        """With `cache`, only passages whose text it does not hold are embedded, and it then holds exactly these passages."""
        texts = [passage_text(p) for p in passages]
        cache = cache if embedder is not None else None
        vectors = None if embedder is None else cache.vectors(texts, embedder.embed) if cache else embedder.embed(texts)   # passages get no instruction
        index = cls._load(list(passages), vectors, embedder, index_type, ann, cache)
        if cache:
            cache.keep(texts, vectors)
        return index

    @classmethod
    def _load(cls, passages: list[Passage], vectors, embedder, index_type: str, ann: AnnParams,
              cache: "VectorCache | None" = None) -> "Index":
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
        return cls(db, passages, embedder, index_type, ann, cache)

    def without(self, doc_id: str) -> "Index":
        """A new index minus one document's passages, from the stored vectors: no embedding and no file read, so it cannot fail
        the way a rebuild can (a withdraw whose rollback failed). This index is left as it is."""
        keep = [i for i, p in enumerate(self._passages) if p.doc_id != doc_id]
        vectors = None if self._matrix is None else self._matrix[keep]
        passages = [self._passages[i] for i in keep]
        index = Index._load(passages, vectors, self._embedder, self._index_type, self._ann, self._cache)
        if self._cache and vectors is not None:
            self._cache.keep([passage_text(p) for p in passages], vectors)   # the dropped document's vectors go too
        return index

    def __len__(self) -> int:
        return len(self._passages)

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
        if scope not in self._scope:   # an unknown label sees shared only, and must not add an ANN cache entry
            scope = SHARED
        allowed = np.isin(self._audience, _audiences(tier)) & np.isin(self._scope, (SHARED, scope))
        q = qvec if qvec is not None else self.embed_query(query, instruct)
        if self._index_type != "flat":
            return self._ann_search(allowed, (tier, scope), q, n)
        scores = self._matrix @ q
        scores = np.where(allowed, scores, -np.inf)   # the audience and scope mask applies before the top-n cut
        order = np.argsort(-scores, kind="stable")[:n]
        return [(self._passages[i], float(scores[i])) for i in order if allowed[i]]

    def _ann_search(self, allowed: np.ndarray, key: tuple[str, str], q: np.ndarray, n: int) -> list[tuple[Passage, float]]:
        """Approximate search over the rows this tier and scope may see: the faiss index holds only those rows (built once, from
        the stored vectors, no new embedding), so a hidden passage cannot be returned."""
        with self._lock:
            if key not in self._ann_cache:
                self._ann_cache[key] = _build_ann(self._index_type, self._ann, self._matrix[allowed]), np.flatnonzero(allowed)
            ann, rows = self._ann_cache[key]
            if not len(rows):
                return []
            scores, ids = ann.search(np.asarray(q, dtype=np.float32)[None], min(n, len(rows)))
        return [(self._passages[rows[i]], float(s)) for s, i in zip(scores[0], ids[0]) if i >= 0]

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


def _build_ann(kind: str, p: AnnParams, vectors: np.ndarray):
    import faiss   # imported here: the exact default path never loads it
    vectors = np.ascontiguousarray(vectors, dtype=np.float32)
    if not len(vectors):
        return None
    dim = vectors.shape[1]
    if kind == "hnsw":
        ann = faiss.IndexHNSWFlat(dim, p.M, faiss.METRIC_INNER_PRODUCT)
        ann.hnsw.efConstruction, ann.hnsw.efSearch = p.ef_construction, p.ef_search
        if len(vectors) <= SEQUENTIAL_HNSW_ROWS:
            for i in range(len(vectors)):   # one row per add: faiss's batch add inserts in parallel threads, a different graph each run
                ann.add(vectors[i:i + 1])
        else:
            ann.add(vectors)   # shortcut: above the cap the graph (and rare misses) vary per build; sequential is 13x slower (ADR 0152)
        return ann
    nlist = min(p.nlist, len(vectors))   # IVF cannot have more clusters than vectors
    ann = faiss.IndexIVFFlat(faiss.IndexFlatIP(dim), dim, nlist, faiss.METRIC_INNER_PRODUCT)
    ann.train(vectors)
    ann.add(vectors)
    ann.nprobe = min(p.nprobe, nlist)
    return ann
