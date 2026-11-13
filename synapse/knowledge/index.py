"""In-memory passage index: SQLite FTS5 keyword search and brute-force cosine vectors, both behind an audience filter.

RRF fusion idea from policy-rag (index.py), re-implemented; no code copied.
"""
import re
import sqlite3
import threading
from typing import TYPE_CHECKING

import numpy as np

from synapse.knowledge.passages import Passage

if TYPE_CHECKING:
    from synapse.knowledge.embed import Embedder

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
    def __init__(self, db: sqlite3.Connection, passages: list[Passage], embedder: "Embedder | None" = None):
        self._db = db
        self._passages = passages
        self._lock = threading.Lock()
        self._embedder = embedder
        self._matrix: np.ndarray | None = None
        if embedder is not None:
            rows = db.execute("SELECT rowid, v FROM vec ORDER BY rowid").fetchall()
            self._matrix = np.vstack([np.frombuffer(v, dtype=np.float32) for _, v in rows]) if rows else np.empty((0, 0), np.float32)
            self._audience = np.array([p.audience for p in passages])

    @classmethod
    def build(cls, passages: list[Passage], embedder: "Embedder | None" = None) -> "Index":
        db = sqlite3.connect(":memory:", check_same_thread=False)
        db.execute("CREATE VIRTUAL TABLE fts USING fts5(body, audience UNINDEXED)")
        db.executemany(
            "INSERT INTO fts(rowid, body, audience) VALUES (?, ?, ?)",
            [(i, f"{p.heading_path}\n{p.text}", p.audience) for i, p in enumerate(passages)],
        )
        if embedder is not None:
            db.execute("CREATE TABLE vec(rowid INTEGER PRIMARY KEY, v BLOB NOT NULL)")
            vectors = embedder.embed([f"{p.heading_path}\n{p.text}" for p in passages])   # passages get no instruction
            db.executemany("INSERT INTO vec(rowid, v) VALUES (?, ?)",
                           [(i, np.asarray(v, dtype=np.float32).tobytes()) for i, v in enumerate(vectors)])
        return cls(db, list(passages), embedder)

    def __len__(self) -> int:
        return len(self._passages)

    def embed_query(self, query: str, instruct: bool = True) -> np.ndarray:
        if self._embedder is None:
            raise RuntimeError("index was built without an embedder")
        return self._embedder.embed([query], query=instruct)[0]

    def vector(self, query: str, tier: str, n: int = 50, instruct: bool = True,
               qvec: np.ndarray | None = None) -> list[tuple[Passage, float]]:
        """qvec is the query's embedding when the caller already has it (one embedding per search)."""
        if self._embedder is None:
            raise RuntimeError("index was built without an embedder")
        allowed = np.isin(self._audience, _audiences(tier))
        if not len(self._passages):
            return []
        scores = self._matrix @ (qvec if qvec is not None else self.embed_query(query, instruct))
        scores = np.where(allowed, scores, -np.inf)   # the audience mask applies before the top-n cut
        order = np.argsort(-scores, kind="stable")[:n]
        return [(self._passages[i], float(scores[i])) for i in order if allowed[i]]

    def fused(self, query: str, tier: str, n: int = 50, k: int = 60, instruct: bool = True,
              qvec: np.ndarray | None = None) -> list[tuple[Passage, float]]:
        if self._embedder is None:
            raise RuntimeError("index was built without an embedder")
        return rrf([self.keyword(query, tier, n), self.vector(query, tier, n, instruct, qvec)], k)

    def keyword(self, query: str, tier: str, n: int = 50) -> list[tuple[Passage, float]]:
        audiences = _audiences(tier)
        expression = match_expression(query)
        if not expression:
            return []
        sql = (f"SELECT rowid, -bm25(fts) FROM fts WHERE fts MATCH ? AND audience IN ({', '.join('?' * len(audiences))}) "
               "ORDER BY bm25(fts) LIMIT ?")
        with self._lock:
            rows = self._db.execute(sql, (expression, *audiences, n)).fetchall()
        return [(self._passages[rowid], score) for rowid, score in rows]
