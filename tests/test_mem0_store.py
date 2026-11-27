"""Contract tests for synapse/memory/mem0_store.py (ADR 0100): Mem0 2.2.1 and qdrant-client 1.20.0 as a store only, the
three private seams, and the byte-level proof that erasure leaves no text. A seam that moves must turn one of these red."""
import hashlib
import importlib.util
import os
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import numpy as np
import pytest

from synapse.memory import mem0_store
from synapse.memory.mem0_store import DIMS, BgeAdapter, Mem0Store, NoLLM, SeamError

ROOT = Path(__file__).resolve().parents[1]
CANARY = "zanzibarquokka"  # no digits: masking must not be what removes it


class WordEmbedder:
    """Stands in for bge-small: a deterministic bag of words in 384 dims, unit length (the same text, the same vector)."""

    def __init__(self):
        self.calls = []

    def embed(self, texts, *, query=False):
        self.calls.append(query)
        out = np.zeros((len(texts), DIMS), dtype=np.float32)
        for i, t in enumerate(texts):
            for w in t.lower().split():
                out[i, int.from_bytes(hashlib.blake2b(w.encode(), digest_size=4).digest(), "big") % DIMS] += 1
        return out / np.maximum(np.linalg.norm(out, axis=1, keepdims=True), 1e-9)


def scan(root: Path, needle: str) -> list[str]:
    return sorted(str(p.relative_to(root)) for p in root.rglob("*") if p.is_file() and needle.encode() in p.read_bytes())


@pytest.fixture
def store(tmp_path):
    s = Mem0Store(tmp_path / "mem0", WordEmbedder())
    yield s
    s.close()


def history_rows(s):
    return s.m.db.connection.execute("SELECT count(*) FROM history").fetchone()[0]


def test_pinned_versions_and_seams(store):
    mem0_store.check_seams()
    from qdrant_client.local.local_collection import LocalCollection
    from qdrant_client.local.persistence import CollectionPersistence
    from qdrant_client.local.qdrant_local import QdrantLocal
    assert QdrantLocal.LARGE_DATA_THRESHOLD == LocalCollection.LARGE_DATA_THRESHOLD == 20_000  # the health alert sits under it
    assert isinstance(store._local(), QdrantLocal)
    assert isinstance(store._local().collections["facts"].storage, CollectionPersistence)
    assert isinstance(store.m.db._lock, type(threading.Lock()))
    cols = lambda t: [r[1] for r in store.m.db.connection.execute(f"PRAGMA table_info({t})")]  # noqa: E731
    assert cols("history") == ["id", "memory_id", "old_memory", "new_memory", "event", "created_at", "updated_at",
                               "is_deleted", "actor_id", "role"]
    assert cols("messages") == ["id", "session_scope", "role", "content", "name", "created_at"]
    assert [p.name for p in store._files()] == ["history.db", "storage.sqlite"] and all(p.is_file() for p in store._files())
    # scores are cosine only: spaCy (entity boost, lemmas) or fastembed (BM25) would rescale them and move every threshold
    assert importlib.util.find_spec("spacy") is None and importlib.util.find_spec("fastembed") is None
    assert store.m.vector_store._has_bm25_slot is True and store.m.vector_store._get_bm25_encoder() is None


def test_a_moved_version_refuses_to_start(tmp_path, monkeypatch):
    monkeypatch.setitem(mem0_store.PINNED, "mem0ai", "9.9.9")
    with pytest.raises(SeamError, match="re-verify seams"):
        Mem0Store(tmp_path / "m", WordEmbedder())


def test_seam_embedder_is_ours(store):
    emb = store.m.embedding_model.inner
    assert isinstance(store.m.embedding_model, BgeAdapter)
    store.add("C1001", "Prefers email", "e", "strong_verified")
    store.search("C1001", "email", top_k=1, threshold=0.0)
    store.near("C1001", "Prefers email", 0.0)
    assert emb.calls == [False, True, False]  # a fact is a passage; a search a query (bge's prefix); a near-dup check a passage


def test_no_model_call(store, monkeypatch):
    calls = []
    monkeypatch.setattr(NoLLM, "generate_response", lambda self, *a, **k: calls.append(1))
    assert isinstance(store.m.llm, NoLLM)
    fid = store.add("C1001", "Prefers email", "e", "strong_verified")
    store.update(fid, "Prefers phone", "f", "strong_verified")
    store.search("C1001", "phone", top_k=5, threshold=0.0)
    store.delete(fid)
    store.delete_all("C1001")
    assert calls == []


def test_the_tripwire_raises():
    with pytest.raises(AssertionError, match="called a model"):
        NoLLM().generate_response([])


def test_scope_update_delete(store):
    a = store.add("C1001", "Prefers phone", "e", "strong_verified")
    store.add("C1002", "Lives in Leeds", "b", "strong_verified")
    assert [x["text"] for x in store.search("C1001", "Leeds", top_k=10, threshold=0.0)] == ["Prefers phone"]
    store.update(a, "Prefers email", "f", "strong_verified")
    assert store.get(a) == "Prefers email"
    assert [x["text"] for x in store.search("C1001", "email", top_k=10, threshold=0.0)] == ["Prefers email"]
    with pytest.raises(Exception):
        store.m.search("x")  # Mem0 itself refuses an unscoped search
    assert store.delete(a) is True and store.delete(a) is False  # idempotent
    assert store.get(a) is None


def test_no_dedup_with_infer_false(store):
    store.add("C1001", "Prefers email", "e", "strong_verified")
    store.add("C1001", "Prefers email", "f", "strong_verified")
    assert len(store.search("C1001", "email", top_k=10, threshold=0.0)) == 2  # the memory service must dedup


def test_search_scores_are_cosine(store):
    store.add("C1001", "Prefers email", "e", "strong_verified")
    store.add("C1001", "Lives in Leeds", "e", "strong_verified")
    hits = store.search("C1001", "prefers email", top_k=10, threshold=0.0)
    assert hits[0]["text"] == "Prefers email" and hits[0]["score"] == pytest.approx(1.0, abs=1e-4)
    assert store.search("C1001", "prefers email", top_k=10, threshold=0.99) == hits[:1]  # the threshold gates the score


def _churn(s):
    """Every write path with the canary: add, update to clean text (no delete), a long fact on overflow pages, delete,
    and delete_all (which also reaches a point no map row names)."""
    a = s.add("C1001", f"Has a dog called {CANARY}", "e", "strong_verified")
    s.update(a, "Has a dog", "f", "strong_verified")
    b = s.add("C1001", f"{CANARY} " * 1000, "e", "strong_verified")  # about 15,000 bytes
    s.delete(b)
    s.add("C1001", f"Dog {CANARY} again", "g", "strong_verified")
    s.delete_all("C1001")
    s.add("C1002", "Lives in Leeds", "b", "strong_verified")


def test_history_holds_no_text_after_each_op(store, tmp_path):
    a = store.add("C1001", f"Has a dog called {CANARY}", "e", "strong_verified")
    assert history_rows(store) == 0
    store.update(a, f"Dog {CANARY} is old", "f", "strong_verified")
    assert history_rows(store) == 0
    store.delete(a)
    assert history_rows(store) == 0
    store.add("C1001", f"{CANARY} twice", "e", "strong_verified")
    store.delete_all("C1001")
    assert history_rows(store) == 0
    assert CANARY.encode() not in Path(store.m.db.db_path).read_bytes()


def test_history_purge_is_load_bearing(store, monkeypatch):
    monkeypatch.setattr(Mem0Store, "_purge_history", lambda self: None)
    store.add("C1001", f"Has a dog called {CANARY}", "e", "strong_verified")
    assert history_rows(store) == 1  # Mem0 writes the text to history: without our purge it stays


def test_messages_table_empty(store):
    _churn(store)
    assert store.m.db.connection.execute("SELECT count(*) FROM messages").fetchone()[0] == 0


def test_secure_delete_on_every_mem0_file(store):
    assert [c.execute("PRAGMA secure_delete").fetchone()[0] for c in store._connections()] == [1, 1]
    sqlite_files = sorted(p for p in store.root.rglob("*") if p.is_file() and p.read_bytes()[:16] == b"SQLite format 3\x00")
    assert sqlite_files == sorted(store._files())  # no other database Mem0 or Qdrant keeps escapes the setting


def test_canary_gone_without_vacuum(store):
    _churn(store)
    assert scan(store.root, CANARY) == []
    assert [x["text"] for x in store.search("C1002", "Leeds", top_k=5, threshold=0.0)] == ["Lives in Leeds"]


@pytest.mark.parametrize("off", [0, 1], ids=["history.db", "storage.sqlite"])
def test_each_secure_delete_setting_is_load_bearing(store, off):
    store._connections()[off].execute("PRAGMA secure_delete=OFF")
    _churn(store)
    assert scan(store.root, CANARY)  # one file keeps the bytes: the setting on that file is what clears it


def test_canary_gone_with_vacuum_only(store):
    for c in store._connections():
        c.execute("PRAGMA secure_delete=OFF")
    _churn(store)
    assert sorted(scan(store.root, CANARY)) == ["history.db", "qdrant/collection/facts/storage.sqlite"]
    store.vacuum()
    assert scan(store.root, CANARY) == []
    assert [x["text"] for x in store.search("C1002", "Leeds", top_k=5, threshold=0.0)] == ["Lives in Leeds"]  # still open


def test_ids_lists_every_point(store):
    a = store.add("C1001", "Prefers email", "e", "strong_verified")
    b = store.add("C1002", "Lives in Leeds", "b", "strong_verified")
    assert store.ids() == {a, b}


def test_telemetry_off_no_socket(tmp_path, monkeypatch):
    seen = []

    def refuse(name):
        def f(*a, **k):
            seen.append(name)
            raise OSError("no network in the memory service")
        return f
    for name in ("connect", "connect_ex", "sendto"):
        monkeypatch.setattr(socket.socket, name, refuse(name))
    monkeypatch.setattr(socket, "getaddrinfo", refuse("getaddrinfo"))
    monkeypatch.setattr(socket, "create_connection", refuse("create_connection"))
    s = Mem0Store(tmp_path / "m", WordEmbedder())
    fid = s.add("C1001", "Prefers email", "e", "strong_verified")
    s.search("C1001", "email", top_k=5, threshold=0.0)
    s.update(fid, "Prefers phone", "e", "strong_verified")
    s.delete(fid)
    s.delete_all("C1001")
    s.close()
    time.sleep(0.2)  # a background sender would have tried by now
    assert seen == []
    assert mem0_store._telemetry.MEM0_TELEMETRY is False and os.environ["MEM0_TELEMETRY"] == "False"


def test_telemetry_on_refuses_to_start(tmp_path, monkeypatch):
    monkeypatch.setattr(mem0_store._telemetry, "MEM0_TELEMETRY", True)
    with pytest.raises(SeamError, match="telemetry"):
        Mem0Store(tmp_path / "m", WordEmbedder())


def test_nothing_written_outside_data_dir(tmp_path):
    """A fresh process as the service starts: MEMORY_DB set, MEM0_DIR not, HOME empty. Every file lands under the data dir."""
    home, data, cwd = tmp_path / "home", tmp_path / "data", tmp_path / "cwd"
    for d in (home, data, cwd):
        d.mkdir()
    code = (
        "import sys, numpy as np\n"
        "from pathlib import Path\n"
        "from synapse.memory.mem0_store import Mem0Store\n"
        "class E:\n"
        "    def embed(self, texts, *, query=False):\n"
        "        v = np.zeros((len(texts), 384), dtype=np.float32); v[:, 0] = 1; return v\n"
        "s = Mem0Store(Path(sys.argv[1]) / 'mem0', E())\n"
        "i = s.add('C1001', 'Prefers email', 'e', 'strong_verified')\n"
        "s.search('C1001', 'email', top_k=3, threshold=0.0); s.update(i, 'Prefers phone', 'e', 'strong_verified')\n"
        "s.delete(i); s.vacuum(); s.close()\n")
    env = {k: v for k, v in os.environ.items() if k not in ("MEM0_DIR", "MEM0_TELEMETRY")}
    env.update(HOME=str(home), MEMORY_DB=str(data / "memory.db"), PYTHONPATH=str(ROOT), TMPDIR=str(tmp_path / "tmp"))
    (tmp_path / "tmp").mkdir()
    subprocess.run([sys.executable, "-c", code, str(data)], cwd=cwd, env=env, check=True, timeout=120)
    assert list(home.rglob("*")) == [] and list(cwd.rglob("*")) == []
    files = {str(p.relative_to(data)) for p in data.rglob("*") if p.is_file()}
    assert "mem0/config.json" in files and "mem0/history.db" in files  # MEM0_DIR defaulted beside MEMORY_DB
    assert "mem0/qdrant/collection/facts/storage.sqlite" in files


def test_second_open_fails_loudly(store):
    with pytest.raises(Exception, match="(?i)already accessed|lock"):
        Mem0Store(store.root, WordEmbedder())


def test_concurrent_ops_serialise(store):
    inside, peak = [0], [0]
    inner = store.m.embedding_model.inner

    class Counting:
        def embed(self, texts, *, query=False):
            inside[0] += 1
            peak[0] = max(peak[0], inside[0])
            time.sleep(0.002)
            try:
                return inner.embed(texts, query=query)
            finally:
                inside[0] -= 1
    store.m.embedding_model.inner = Counting()
    errors = []

    def work(n):
        try:
            for i in range(10):
                store.add(f"C{n}", f"fact {n} {i}", "e", "strong_verified")
                store.search(f"C{n}", "fact", top_k=3, threshold=0.0)
        except Exception as e:  # noqa: BLE001
            errors.append(e)
    threads = [threading.Thread(target=work, args=(n,)) for n in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == [] and peak[0] == 1 and len(store.ids()) == 60


def test_no_fact_text_or_customer_id_in_any_log(store, caplog):
    caplog.set_level("DEBUG")
    fid = store.add("C1001", f"Has a dog called {CANARY}", "e", "strong_verified")
    store.update(fid, f"The dog {CANARY} is old", "f", "strong_verified")
    store.search("C1001", CANARY, top_k=3, threshold=0.0)
    store.near("C1001", CANARY, 0.0)
    store.delete(fid)
    store.delete_all("C1001")
    text = "\n".join(r.getMessage() for r in caplog.records)
    assert CANARY not in text and "C1001" not in text


def test_only_mem0_store_imports_mem0():
    import ast
    bad = []
    for p in sorted((ROOT / "synapse").rglob("*.py")):
        for n in ast.walk(ast.parse(p.read_text())):
            names = [a.name for a in n.names] if isinstance(n, ast.Import) else [n.module or ""] if isinstance(n, ast.ImportFrom) else []
            if any(x == "mem0" or x.startswith("mem0.") for x in names) and p.name != "mem0_store.py":
                bad.append(str(p.relative_to(ROOT)))
    assert bad == []


def test_the_agent_and_the_memory_app_import_without_mem0(tmp_path):
    """The agent imports the extractor (and so memory.app): mem0 at import would write ~/.mem0 on a read-only root."""
    code = "import sys, synapse.memory.extract, synapse.memory.app; assert 'mem0' not in sys.modules, 'mem0 imported'"
    env = {k: v for k, v in os.environ.items() if k != "MEM0_DIR"}
    env.update(HOME=str(tmp_path), PYTHONPATH=str(ROOT))
    subprocess.run([sys.executable, "-c", code], cwd=tmp_path, env=env, check=True, timeout=120)
    assert list(tmp_path.rglob("*")) == []
