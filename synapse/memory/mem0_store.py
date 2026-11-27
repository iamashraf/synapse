"""Mem0 OSS behind the memory service's gate (ADR 0100). The only module that imports mem0.

Mem0 is used as a store and a search, never as a decider: add(infer=False), update(id), delete(id), delete_all(user_id),
search(filters={"user_id"}) and get(id). The memory service is offline and keyless, so Mem0 never gets a model.
user_id is the verified customer id (never a run_id: Mem0 filters by every id passed), agent_id the tier reached,
metadata {call, tier, src} the provenance. Dedup, ownership, tier, retention and erasure are the caller's (app.py).

Three private seams, each pinned by tests/test_mem0_store.py to mem0ai 2.2.1 and qdrant-client 1.20.0:
1. Memory.llm and Memory.embedding_model are replaced after construction (no public route for our local embedder).
2. Mem0's private history table holds old and new text with no customer column: the whole table is emptied after
   every write (nothing reads it).
3. SQLite secure_delete is set on Mem0's history connection and on Qdrant local's storage.sqlite connection, so a
   delete or an overwrite zeroes the old bytes; VACUUM of both files stays as the fallback after erasure and the sweep."""
import logging
import os
import sqlite3
import threading
from importlib.metadata import version
from pathlib import Path

# Both are read once, at import of mem0. Telemetry is assigned, never defaulted: off whatever the environment says.
# MEM0_DIR (Mem0's config.json) lands beside the memory database unless compose names it (/data/mem0).
os.environ["MEM0_TELEMETRY"] = "False"
os.environ.setdefault("MEM0_DIR", str(Path(os.environ.get("MEMORY_DB", "results/memory.db")).resolve().parent / "mem0"))

import mem0.memory.telemetry as _telemetry  # noqa: E402
from mem0 import Memory  # noqa: E402
from mem0.embeddings.base import EmbeddingBase  # noqa: E402
from mem0.llms.base import LLMBase  # noqa: E402
from qdrant_client.local.qdrant_local import QdrantLocal  # noqa: E402

# Mem0 logs fact text at INFO ("Updating memory with data=...") and error text that can quote it; service logs are never
# erased, so neither library logs anything below CRITICAL here. Our own log lines carry types and counts only.
for _name in ("mem0", "qdrant_client"):
    logging.getLogger(_name).setLevel(logging.CRITICAL)

PINNED = {"mem0ai": "2.2.1", "qdrant-client": "1.20.0"}
COLLECTION = "facts"
DIMS = 384  # bge-small-en-v1.5
LOCK = threading.Lock()  # process-wide: Qdrant local allows one client per folder; every Mem0 call, purge and VACUUM


class SeamError(RuntimeError):
    """A pinned version or private name moved: re-verify the seams (ADR 0100) before running this store."""


def check_seams() -> None:
    """Refuse to run on anything but the versions the contract tests pin, or with telemetry on."""
    if _telemetry.MEM0_TELEMETRY:
        raise SeamError("Mem0 telemetry is on: refusing to start (MEM0_TELEMETRY must be False)")
    got = {p: version(p) for p in PINNED}
    if got != PINNED:
        raise SeamError(f"re-verify seams: pinned {PINNED}, installed {got}")


class NoLLM(LLMBase):
    """Tripwire: the memory service has no model, so any call is a contract break."""

    def __init__(self, config=None):
        super().__init__(config)

    def generate_response(self, *a, **k):
        raise AssertionError("Mem0 called a model")


class BgeAdapter(EmbeddingBase):
    """Our embedder (synapse/knowledge/embed.py's interface) as Mem0's: a search is a query (bge query prefix), an add or
    update is a passage. `passage` makes a search embed its text as a passage too (the near-duplicate check)."""

    def __init__(self, inner, dims: int = DIMS):
        super().__init__(None)
        self.inner, self.config.embedding_dims, self.passage = inner, dims, False

    def embed(self, text, memory_action=None):
        return self.inner.embed([text], query=memory_action == "search" and not self.passage)[0].tolist()


class Mem0Store:
    def __init__(self, root: Path, embedder, dims: int = DIMS):
        check_seams()
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        with LOCK:
            self.m = Memory.from_config({
                "llm": {"provider": "openai", "config": {"api_key": "unused"}},  # replaced below; never called
                "embedder": {"provider": "openai", "config": {"api_key": "unused", "embedding_dims": dims}},
                "vector_store": {"provider": "qdrant", "config": {
                    "path": str(self.root / "qdrant"), "on_disk": True, "collection_name": COLLECTION, "embedding_model_dims": dims}},
                "history_db_path": str(self.root / "history.db")})
            self.m.llm, self.m.embedding_model = NoLLM(), BgeAdapter(embedder, dims)  # seam 1
            for c in self._connections():  # seam 3
                c.execute("PRAGMA secure_delete=ON")

    # private names, one place: tests/test_mem0_store.py::test_pinned_versions_and_seams checks each
    def _local(self) -> QdrantLocal:
        return self.m.vector_store.client._client

    def _connections(self) -> list[sqlite3.Connection]:
        return [self.m.db.connection, self._local().collections[COLLECTION].storage.storage]

    def _files(self) -> list[Path]:
        return [Path(self.m.db.db_path), self.root / "qdrant" / "collection" / COLLECTION / "storage.sqlite"]

    def _purge_history(self) -> None:  # seam 2: the whole table, not by id (delete_all writes rows for points we never mapped)
        with self.m.db._lock:
            self.m.db.connection.execute("DELETE FROM history")
            self.m.db.connection.execute("DELETE FROM messages")  # empty under infer=False; cleared all the same
            self.m.db.connection.commit()

    def add(self, customer: str, text: str, call_id: str, tier: str) -> str:
        with LOCK:
            try:
                r = self.m.add([{"role": "user", "content": text}], user_id=customer, agent_id=tier,
                               metadata={"call": call_id, "tier": tier, "src": "extract"}, infer=False)
            finally:
                self._purge_history()
        return r["results"][0]["id"]

    def update(self, mem0_id: str, text: str, call_id: str, tier: str) -> None:
        with LOCK:
            try:
                self.m.update(mem0_id, text=text, metadata={"call": call_id, "tier": tier, "src": "extract"})
            finally:
                self._purge_history()

    def delete(self, mem0_id: str) -> bool:
        """False when the point is already gone (idempotent: erasure and the sweep may retry)."""
        with LOCK:
            try:
                self.m.delete(mem0_id)
                return True
            except ValueError:
                return False
            finally:
                self._purge_history()

    def delete_all(self, customer: str) -> None:
        with LOCK:
            try:
                self.m.delete_all(user_id=customer)
            finally:
                self._purge_history()

    def search(self, customer: str, q: str, top_k: int, threshold: float) -> list[dict]:
        """[{id, text, score}], one customer only. threshold gates the cosine score (no BM25 or entity boost installed)."""
        with LOCK:
            r = self.m.search(q, filters={"user_id": customer}, top_k=top_k, threshold=threshold)
        return [{"id": x["id"], "text": x["memory"], "score": x["score"]} for x in r["results"]]

    def near(self, customer: str, text: str, threshold: float) -> dict | None:
        """The customer's fact closest to `text`, scored passage against passage (bge scores an identical text 0.93 as
        query against passage, 1.0 as passage against passage), or None under `threshold`."""
        with LOCK:
            self.m.embedding_model.passage = True
            try:
                r = self.m.search(text, filters={"user_id": customer}, top_k=1, threshold=threshold)
            finally:
                self.m.embedding_model.passage = False
        return next(({"id": x["id"], "text": x["memory"], "score": x["score"]} for x in r["results"]), None)

    def get(self, mem0_id: str) -> str | None:
        with LOCK:
            r = self.m.get(mem0_id)
        return r["memory"] if r else None

    def ids(self) -> set[str]:
        """Every point id in the store (orphan recovery at startup)."""
        out, offset = set(), None
        with LOCK:
            while True:
                pts, offset = self.m.vector_store.client.scroll(COLLECTION, limit=1000, offset=offset,
                                                                  with_payload=False, with_vectors=False)
                out |= {str(p.id) for p in pts}
                if offset is None:
                    return out

    def vacuum(self) -> None:
        """Fallback layer after erasure and the sweep: rewrite both files from live rows."""
        with LOCK:
            with self.m.db._lock:
                for c in self._connections():
                    c.commit()
                    c.execute("VACUUM")

    def close(self) -> None:
        with LOCK:
            self.m.vector_store.client.close()
            self.m.close()
