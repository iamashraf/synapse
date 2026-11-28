"""Passage vector cache (ADR 0150): a document change embeds only that document's passages, a restart reuses the file,
and the cache (memory and file) holds exactly the live index's passages, never any text."""
import os
import stat
from pathlib import Path

import numpy as np
import pytest
from knowledge_fakes import FakeEmbedder, count_words, write

from synapse.knowledge.index import Index, passage_text
from synapse.knowledge.passages import load_corpus
from synapse.knowledge.vectorcache import VectorCache

QUERIES = ["giraffe surcharge", "wire fees", "zebra", "monthly fee pounds"]


class Spy(FakeEmbedder):
    def __init__(self):
        self.seen: list[str] = []

    def embed(self, texts, *, query=False):
        if not query:
            self.seen += texts
        return super().embed(texts, query=query)


@pytest.fixture
def bank(tmp_path) -> Path:
    root = tmp_path / "bank"
    root.mkdir()
    write(root, "wire-fees", "public", "# Wire fees\n\nAn outbound wire costs forty two pounds.\n\n## Inbound\n\nInbound wires are free.")
    write(root, "card-fees", "verified", "# Card fees\n\nThe monthly fee is five pounds.")
    return root


def same(a: Index, b: Index) -> None:
    assert [p.passage_id for p in a._passages] == [p.passage_id for p in b._passages]
    np.testing.assert_allclose(a._matrix, b._matrix, atol=1e-6)
    for q in QUERIES:
        assert [p.passage_id for p, _ in a.fused(q, "verified")] == [p.passage_id for p, _ in b.fused(q, "verified")]


def build(root, embedder, cache=None, extra=None) -> Index:
    return Index.build(load_corpus(root, count_words, extra=extra), embedder, cache=cache)


def test_a_new_document_embeds_only_its_passages_and_the_index_matches_a_cold_build(bank, tmp_path):
    spy, cache = Spy(), VectorCache()
    same(build(bank, spy, cache), build(bank, FakeEmbedder()))
    first = len(spy.seen)
    assert first == len(load_corpus(bank, count_words))
    spy.seen.clear()
    same(build(bank, spy, cache), build(bank, FakeEmbedder()))
    assert spy.seen == []   # nothing changed: nothing embedded
    write(bank, "giraffe-fees", "public", "# Giraffe fees\n\nThe giraffe surcharge is eight pounds.")
    warm = build(bank, spy, cache)
    assert spy.seen == [passage_text(p) for p in warm._passages if p.doc_id == "giraffe-fees"]
    same(warm, build(bank, FakeEmbedder()))


def test_the_key_is_the_embedded_text_so_a_heading_change_is_embedded_again(bank):
    spy, cache = Spy(), VectorCache()
    build(bank, spy, cache)
    spy.seen.clear()
    write(bank, "card-fees", "verified", "# Card charges\n\nThe monthly fee is five pounds.")   # same body, new heading path
    warm = build(bank, spy, cache)
    assert spy.seen and all(t.startswith("Card charges") for t in spy.seen)
    same(warm, build(bank, FakeEmbedder()))


def test_a_withdrawn_document_leaves_the_cache_and_the_file(bank, tmp_path):
    path = tmp_path / "data" / "passage-vectors.npz"
    cache = VectorCache(path, "model-a", 64)
    write(bank, "giraffe-fees", "public", "# Giraffe fees\n\nThe giraffe surcharge is eight pounds.")
    index = build(bank, FakeEmbedder(), cache)
    giraffe = {VectorCache.key(passage_text(p)) for p in index._passages if p.doc_id == "giraffe-fees"}
    assert giraffe <= set(cache._vectors) and giraffe <= set(np.load(path)["keys"])
    (bank / "giraffe-fees.md").unlink()
    build(bank, FakeEmbedder(), cache)
    assert not giraffe & set(cache._vectors)
    assert not giraffe & set(np.load(path)["keys"])


def test_the_drop_after_a_failed_rollback_also_drops_the_vectors(bank, tmp_path):
    path = tmp_path / "passage-vectors.npz"
    cache = VectorCache(path, "model-a", 64)
    index = build(bank, FakeEmbedder(), cache)
    wire = {VectorCache.key(passage_text(p)) for p in index._passages if p.doc_id == "wire-fees"}
    smaller = index.without("wire-fees")
    assert not wire & set(cache._vectors) and not wire & set(np.load(path)["keys"])
    assert len(cache._vectors) == len(smaller)


def test_the_file_holds_hashes_and_vectors_only_owner_only(bank, tmp_path):
    path = tmp_path / "passage-vectors.npz"
    build(bank, FakeEmbedder(), VectorCache(path, "model-a", 64))
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
    with np.load(path, allow_pickle=False) as z:
        assert set(z.files) == {"model", "keys", "vectors"}
        assert all(len(k) == 64 and set(k) <= set("0123456789abcdef") for k in z["keys"])
    raw = path.read_bytes()
    assert b"forty two" not in raw and b"monthly" not in raw and "forty two".encode("utf-32-le") not in raw


def test_a_restart_reuses_the_file_and_another_model_does_not(bank, tmp_path):
    path = tmp_path / "passage-vectors.npz"
    cold = build(bank, FakeEmbedder(), VectorCache(path, "model-a", 64))
    spy = Spy()
    same(build(bank, spy, VectorCache(path, "model-a", 64)), cold)
    assert spy.seen == []
    build(bank, spy, VectorCache(path, "model-b", 64))
    assert len(spy.seen) == len(cold)


@pytest.mark.parametrize("content", [b"", b"not a zip", b"PK\x03\x04broken"])
def test_an_unreadable_file_means_a_full_embed_never_a_failed_start(bank, tmp_path, content):
    path = tmp_path / "passage-vectors.npz"
    path.write_bytes(content)
    spy = Spy()
    same(build(bank, spy, VectorCache(path, "model-a", 64)), build(bank, FakeEmbedder()))
    assert len(spy.seen) == len(load_corpus(bank, count_words))


def test_a_file_whose_shape_is_wrong_is_ignored(bank, tmp_path):
    path = tmp_path / "passage-vectors.npz"
    keys = [VectorCache.key(passage_text(p)) for p in load_corpus(bank, count_words)]
    np.savez(path, model=np.array("model-a"), keys=np.array(keys), vectors=np.zeros((len(keys) - 1, 64), np.float32))
    spy = Spy()
    build(bank, spy, VectorCache(path, "model-a", 64))
    assert len(spy.seen) == len(load_corpus(bank, count_words))


def test_a_failed_save_never_fails_the_build_and_leaves_no_stale_file(bank, tmp_path, monkeypatch, caplog):
    path = tmp_path / "passage-vectors.npz"
    cache = VectorCache(path, "model-a", 64)
    write(bank, "giraffe-fees", "public", "# Giraffe fees\n\nThe giraffe surcharge is eight pounds.")
    build(bank, FakeEmbedder(), cache)
    assert path.exists()
    (bank / "giraffe-fees.md").unlink()
    monkeypatch.setattr(np, "savez", lambda *a, **k: (_ for _ in ()).throw(OSError("disk full")))
    index = build(bank, FakeEmbedder(), cache)
    assert len(index) == len(load_corpus(bank, count_words))
    assert not path.exists()   # the old file still held the withdrawn document's vectors
    assert not list(tmp_path.glob(".*.tmp"))
    assert "giraffe" not in caplog.text and "surcharge" not in caplog.text


def test_no_cache_builds_as_before(bank):
    same(Index.build(load_corpus(bank, count_words), FakeEmbedder()), build(bank, FakeEmbedder(), VectorCache()))


def test_model_id_covers_the_model_files_and_is_none_without_them(tmp_path):
    from synapse.knowledge.embed import model_id
    assert model_id(tmp_path) is None
    (tmp_path / "model.onnx").write_bytes(b"m1")
    (tmp_path / "tokenizer.json").write_bytes(b"t")
    a = model_id(tmp_path)
    (tmp_path / "model.onnx").write_bytes(b"m2")
    assert a and model_id(tmp_path) not in (None, a)


def test_the_service_approve_and_withdraw_embed_only_the_changed_document(tmp_path, monkeypatch):
    """The production wiring (_build_index): an approve embeds the new document's passages only, and a restart reuses the file."""
    import base64
    from fastapi.testclient import TestClient
    from synapse.knowledge import embed
    from synapse.knowledge.app import create_app

    seen: list[str] = []

    class Model(Spy):
        def __init__(self, model_dir=None):
            self.seen = seen

        count_tokens = staticmethod(count_words)

    for name in ("BgeEmbedder", "TokenCounter"):
        monkeypatch.setattr(embed, name, Model)
    monkeypatch.setattr(embed, "model_dir", lambda: tmp_path)
    monkeypatch.setattr(embed, "model_id", lambda d: "model-a")
    bank = tmp_path / "bank"
    bank.mkdir()
    write(bank, "bank-doc", "public", "# Bank doc\nThe monthly fee is five pounds.")
    monkeypatch.setenv("KNOWLEDGE_DOCS", str(bank))
    monkeypatch.setenv("KNOWLEDGE_DB", str(tmp_path / "data" / "answers.db"))
    for k in ("KNOWLEDGE_DRAFTS", "KNOWLEDGE_APPROVED", "KNOWLEDGE_WITHDRAWN", "KNOWLEDGE_SETTINGS"):
        monkeypatch.delenv(k, raising=False)

    class State:
        def get_state(self, call_id, token, caller_sid=""):
            return {"state": "verified"}

    token = "w" * 48
    auth = {"Authorization": f"Bearer {token}"}
    app = lambda: TestClient(create_app(callstate=State(), write_token=token, read_token="r" * 48))
    client = app()
    assert seen == ["Bank doc\nThe monthly fee is five pounds."]
    seen.clear()
    body = base64.b64encode(b"# Giraffe fees\n\nThe giraffe surcharge is eight pounds.\n").decode()
    assert client.post("/documents", headers=auth, json={"filename": "giraffe-fees.md", "content_b64": body, "audience": "public"}).status_code == 200
    assert client.post("/documents/giraffe-fees/approve", headers=auth, json={"approved_by": "admin.one"}).status_code == 200
    assert seen == ["Giraffe fees\nThe giraffe surcharge is eight pounds."]
    seen.clear()
    assert client.post("/documents/giraffe-fees/withdraw", headers=auth, json={"withdrawn_by": "admin.one"}).status_code == 200
    assert seen == []
    assert len(np.load(tmp_path / "data" / "passage-vectors.npz")["keys"]) == 1
    app()   # a restart
    assert seen == []


def test_mid_rebuild_a_read_shows_the_draft_until_the_approve_is_done(tmp_path):
    """The console's re-read after a result not known counts `approved` as done: the draft must be what a read finds while the
    approve's rebuild runs. A withdraw already reads withdrawn then (the move is its commit point), and a failed rebuild moves it back."""
    from synapse.knowledge.docstore import DocStore
    store = DocStore(*(tmp_path / d for d in ("bank", "drafts", "approved", "withdrawn")))
    for d in ("bank", "drafts"):
        (tmp_path / d).mkdir()
    draft = lambda doc_id: (tmp_path / "drafts" / f"{doc_id}.md").write_text(
        f"---\naudience: public\napproved_by: draft\neffective_date: 2026-01-01\n---\n# {doc_id}\n\nSome text.\n", encoding="utf-8")
    seen = []
    read = lambda doc_id: lambda: seen.append(store.get(doc_id)["status"])
    draft("old-doc")
    store.approve("old-doc", "admin.one", read("old-doc"))
    draft("new-doc")
    store.approve("new-doc", "admin.one", lambda: seen.extend([store.get("new-doc")["status"], store.get("old-doc")["status"]]), supersedes="old-doc")
    store.withdraw("new-doc", "admin.one", read("new-doc"))
    assert seen == ["draft", "draft", "withdrawn", "withdrawn"]
    assert store.get("old-doc")["status"] == "withdrawn" and store.get("new-doc")["status"] == "withdrawn"


@pytest.mark.parametrize("vectors", [np.zeros((3, 7), np.float32), np.zeros((3, 64), np.float64), np.zeros((3, 64, 1), np.float32)])
def test_a_file_of_the_wrong_width_or_type_is_a_miss_never_a_failed_build(bank, tmp_path, vectors):
    path = tmp_path / "passage-vectors.npz"
    keys = [VectorCache.key(passage_text(p)) for p in load_corpus(bank, count_words)]
    assert len(keys) == 3
    np.savez(path, model=np.array("model-a"), keys=np.array(keys), vectors=vectors)
    spy = Spy()
    same(build(bank, spy, VectorCache(path, "model-a", 64)), build(bank, FakeEmbedder()))
    assert len(spy.seen) == 3


def _bomb(path: Path, rows: int, header_rows: int | None = None) -> None:
    """A deflated npz whose vectors member is `rows` x 64 zeros: small on disk, large once loaded."""
    import zipfile
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, arr in (("model", np.array("model-a")), ("keys", np.full(header_rows or rows, "a" * 64, dtype="<U64"))):
            with zf.open(f"{name}.npy", "w") as f:
                np.lib.format.write_array(f, arr)
        with zf.open("vectors.npy", "w", force_zip64=True) as f:
            np.lib.format.write_array_header_2_0(f, {"descr": "<f4", "fortran_order": False, "shape": (header_rows or rows, 64)})
            left = rows * 64 * 4
            while left:
                f.write(bytes(min(left, 1 << 20)))
                left -= min(left, 1 << 20)


@pytest.mark.parametrize("rows, header_rows", [(400_000, None), (400_000, 3)])
def test_a_compressed_bomb_is_refused_before_any_data_is_read(tmp_path, rows, header_rows, caplog):
    """400k x 64 floats (100 MB) deflate to about 100 KB: the loader must refuse from the zip and .npy headers alone."""
    import tracemalloc
    path = tmp_path / "passage-vectors.npz"
    _bomb(path, rows, header_rows)
    assert path.stat().st_size < 2_000_000
    tracemalloc.start()
    try:
        cache = VectorCache(path, "model-a", 64)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert cache._vectors == {}
    assert peak < 5_000_000, peak
    assert "unreadable" in caplog.text


class _Payload:
    def __init__(self, flag):
        self.flag = str(flag)

    def __reduce__(self):
        return (os.mkdir, (self.flag,))   # unpickling creates the flag folder


@pytest.mark.parametrize("headers_checked", [True, False])
def test_a_pickled_member_is_never_unpickled(tmp_path, monkeypatch, headers_checked):
    """Refused by the header check (an object dtype), and, with that check bypassed, by np.load's allow_pickle=False."""
    from synapse.knowledge import vectorcache
    path, flag = tmp_path / "passage-vectors.npz", tmp_path / "pwned"
    keys = np.empty(1, dtype=object)
    keys[0] = _Payload(flag)
    np.savez(path, model=np.array("model-a"), keys=keys, vectors=np.zeros((1, 64), np.float32), allow_pickle=True)
    if not headers_checked:
        monkeypatch.setattr(vectorcache, "_member", lambda zf, name: {"vectors.npy": ((1, 64), np.dtype("<f4")), "keys.npy": ((1,), np.dtype("<U64")),
                                                                      "model.npy": ((), np.dtype("<U7"))}[name])
    assert VectorCache(path, "model-a", 64)._vectors == {}
    assert not flag.exists()
