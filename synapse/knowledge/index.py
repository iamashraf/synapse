"""In-memory passage index: SQLite FTS5 keyword search with an audience filter."""
import re
import sqlite3
import threading

from synapse.knowledge.passages import Passage

TIER_AUDIENCES = {"unverified": ("public",), "verified": ("public", "verified")}
STOPWORDS = frozenset(
    "a an and are at be can do does for from get have how i if in is it me my of on or the there this to what when where which will with you your".split()
)


def match_expression(query: str) -> str:
    """Caller text as an FTS5 OR of quoted words. \\w+ cannot contain a quote, so no FTS5 syntax survives."""
    words = [w for w in re.findall(r"\w+", query.lower()) if w not in STOPWORDS]
    return " OR ".join(f'"{w}"' for w in words)


class Index:
    def __init__(self, db: sqlite3.Connection, passages: list[Passage]):
        self._db = db
        self._passages = passages
        self._lock = threading.Lock()

    @classmethod
    def build(cls, passages: list[Passage]) -> "Index":
        db = sqlite3.connect(":memory:", check_same_thread=False)
        db.execute("CREATE VIRTUAL TABLE fts USING fts5(body, audience UNINDEXED)")
        db.executemany(
            "INSERT INTO fts(rowid, body, audience) VALUES (?, ?, ?)",
            [(i, f"{p.heading_path}\n{p.text}", p.audience) for i, p in enumerate(passages)],
        )
        return cls(db, list(passages))

    def __len__(self) -> int:
        return len(self._passages)

    def keyword(self, query: str, tier: str, n: int = 50) -> list[tuple[Passage, float]]:
        if tier not in TIER_AUDIENCES:
            raise ValueError(f"unknown tier: {tier!r}")
        audiences = TIER_AUDIENCES[tier]
        expression = match_expression(query)
        if not expression:
            return []
        sql = (f"SELECT rowid, -bm25(fts) FROM fts WHERE fts MATCH ? AND audience IN ({', '.join('?' * len(audiences))}) "
               "ORDER BY bm25(fts) LIMIT ?")
        with self._lock:
            rows = self._db.execute(sql, (expression, *audiences, n)).fetchall()
        return [(self._passages[rowid], score) for rowid, score in rows]
