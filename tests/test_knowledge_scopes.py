"""Scoped indexes, the faiss index behind a setting, and the per-agent retrieval settings."""
import os

import numpy as np
import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from knowledge_fakes import FakeEmbedder, count_words, drop_floor_for_fake_scores, write
from synapse.knowledge import search
from synapse.knowledge.app import create_app
from synapse.knowledge.check import KnowledgeCheck
from synapse.knowledge.index import AnnParams, Index
from synapse.knowledge.passages import Passage, load_corpus
from synapse.knowledge.settings import RetrievalSettings, load_settings
from synapse.workers.lines import source_line
from synapse.workers.output import checked_text
from test_knowledge_app import FakeCallState, auth
from test_output_check import agen, collect


class CountingEmbedder(FakeEmbedder):
    def __init__(self):
        self.texts = []

    def embed(self, texts, *, query=False):
        if not query:
            self.texts += texts
        return super().embed(texts, query=query)


def corpus(tmp_path):
    def doc(name, scope, body):
        write(tmp_path, name, "public", body)
        if scope:
            p = tmp_path / f"{name}.md"
            p.write_text(p.read_text().replace("---\naudience", f"---\nscope: {scope}\naudience", 1))
    doc("policy-shared", None, "# Policy\n## Complaints\nA complaint is answered within eight weeks.")
    doc("cards-only", "cards", "# Cards\n## Lost\nFreeze a lost card in the app. The cards team replaces it free.")
    doc("loans-only", "loans", "# Loans\n## Rates\nThe loans team quotes a representative rate of 7 percent.")
    return load_corpus(tmp_path, count_words)


def ids(hits):
    return {p.passage_id for p, _ in hits}


@pytest.fixture(params=["flat", "hnsw", "ivf"])
def scoped(tmp_path, request):
    if request.param != "flat":
        pytest.importorskip("faiss")
    emb = CountingEmbedder()
    return Index.build(corpus(tmp_path), emb, request.param), emb


@pytest.mark.parametrize("method", ["keyword", "vector", "fused"])
def test_scope_never_sees_another_scopes_documents(scoped, method):
    index, _ = scoped
    q = "lost card complaint loans rate"
    cards, loans = (getattr(index, method)(q, "unverified", scope=s) for s in ("cards", "loans"))
    assert "loans-only#0" not in ids(cards) and "cards-only#0" not in ids(loans)
    assert "policy-shared#0" in ids(cards) and "policy-shared#0" in ids(loans)   # shared text is visible to both
    default = ids(getattr(index, method)(q, "unverified"))   # no scope: shared only
    assert default <= {"policy-shared#0"}


def test_shared_text_is_embedded_once(scoped):
    index, emb = scoped
    assert len(emb.texts) == len(index) == 3   # one embedding per passage, however many scopes see it
    index.vector("complaint", "unverified", scope="cards"), index.vector("complaint", "unverified", scope="loans")
    assert len(emb.texts) == 3   # searching a scope never embeds a document


def test_search_scope_reaches_the_gate_and_the_ranking(tmp_path, monkeypatch):
    drop_floor_for_fake_scores(monkeypatch)
    monkeypatch.setattr(search, "GATE_THRESHOLD", 0.0)
    index = Index.build(corpus(tmp_path), FakeEmbedder())
    r = search.search(index, "loans team representative rate", "unverified", scope="cards")
    assert "loans-only#0" not in ids(r.passages)


def test_floor_holds_through_search_when_threshold_is_configured_below_it(tmp_path, monkeypatch):
    """Rebase hazard: the gate must use effective_threshold(), not the raw GATE_THRESHOLD, or a threshold below the floor lets weak matches through."""
    index = Index.build(corpus(tmp_path), FakeEmbedder())
    monkeypatch.setattr(search, "GATE_THRESHOLD", 0.0)
    q = "rate"   # a weak match: scores under the floor
    r = search.search(index, q, "unverified", scope="loans")
    assert 0 < r.gate_score < search.GATE_FLOOR and r.status == "not_in_context" and not r.passages
    monkeypatch.setattr(search, "GATE_FLOOR", 0.0)   # control: without the floor the same query passes
    assert search.search(index, q, "unverified", scope="loans").status == "ok"


def test_tagged_gate_keeps_the_scope(tmp_path, monkeypatch):
    drop_floor_for_fake_scores(monkeypatch)
    monkeypatch.setattr(search, "GATE_THRESHOLD", 0.0)
    pas = [Passage("a#0", "a", "A", "A", "public", "loans team representative rate", tags=("lending",), scope="loans"),
           Passage("b#0", "b", "B", "B", "public", "complaint answered eight weeks", tags=("service",))]
    index = Index.build(pas, FakeEmbedder())
    assert search.search(index, "loans team representative rate", "unverified", "lending", scope="cards").status == "not_in_context"
    assert search.search(index, "loans team representative rate", "unverified", "lending", scope="loans").status == "ok"


def test_ann_cache_is_bounded_by_known_scopes(tmp_path, monkeypatch):
    class FakeAnn:   # stands in for faiss: the bound is on the cache, not the search
        def search(self, q, n):
            return np.zeros((1, n), np.float32), np.arange(n)[None]
    monkeypatch.setattr("synapse.knowledge.index._build_ann", lambda *a: FakeAnn())
    index = Index.build(corpus(tmp_path), FakeEmbedder(), "hnsw")
    for i in range(50):
        index.vector("lost card", "unverified", scope=f"junk{i}")
    assert len(index._ann_cache) == 1   # every unknown label shares the one (tier, shared) entry


def test_bad_scope_is_refused_at_load(tmp_path):
    write(tmp_path, "x", "public", "# T\n## S\nText.")
    p = tmp_path / "x.md"
    p.write_text(p.read_text().replace("---\naudience", "---\nscope: Bad Scope!\naudience", 1))
    with pytest.raises(ValueError, match="scope"):
        load_corpus(tmp_path, count_words)


# --- the approximate index

def test_ann_matches_exact_on_the_fixture():
    """Recall of the top-5 against exact search on 2000 unit vectors in 3 scopes: at least 0.95 for HNSW, 0.85 for IVF at nprobe 8 of 16 (random vectors are the worst case for IVF)."""
    pytest.importorskip("faiss")
    rng = np.random.default_rng(7)
    vecs = rng.normal(size=(2000, 32)).astype(np.float32)
    vecs /= np.linalg.norm(vecs, axis=1, keepdims=True)
    passages = [Passage(f"d#{i}", "d", "D", "D", "public", f"t{i}", scope=("shared", "a", "b")[i % 3]) for i in range(2000)]

    class Fixed:
        def embed(self, texts, *, query=False):
            return vecs[[int(t.rsplit("t", 1)[1]) for t in texts]] if not query else np.asarray(self.q)[None]

    emb = Fixed()
    indexes = {"flat": Index.build(passages, emb), "hnsw": Index.build(passages, emb, "hnsw"),
               "ivf": Index.build(passages, emb, "ivf", AnnParams(nlist=16, nprobe=8))}
    queries = rng.normal(size=(40, 32)).astype(np.float32)
    for kind in ("hnsw", "ivf"):
        hit = total = 0
        for q in queries:
            q /= np.linalg.norm(q)
            exact = ids(indexes["flat"].vector("", "unverified", n=5, qvec=q, scope="a"))
            got = ids(indexes[kind].vector("", "unverified", n=5, qvec=q, scope="a"))
            hit, total = hit + len(exact & got), total + 5
            assert all(passages[int(i.split("#")[1])].scope in ("shared", "a") for i in got)
        assert hit / total >= {"hnsw": 0.95, "ivf": 0.85}[kind], (kind, hit / total)


def test_ann_recall_on_the_shipped_corpus():
    """Golden questions on the real documents (189 passages, hashed-word vectors), top 3 against exact: HNSW identical, IVF (8 clusters,
    4 probed) at least 0.9. Stated recall; the eval gate re-measures with the real embedder."""
    pytest.importorskip("faiss")
    from test_knowledge_corpus import DOCS
    from test_knowledge_corpus import load as questions
    passages = load_corpus(DOCS, count_words)
    exact = Index.build(passages, FakeEmbedder())
    for kind, floor in (("hnsw", 1.0), ("ivf", 0.9)):
        ann = Index.build(passages, FakeEmbedder(), kind)
        hit = total = 0
        for q in questions():
            want = {p.passage_id for p, _ in exact.vector(q["question"], "verified", n=3)}
            hit, total = hit + len(want & {p.passage_id for p, _ in ann.vector(q["question"], "verified", n=3)}), total + 3
        assert hit / total >= floor, (kind, hit / total)


def test_hnsw_build_is_deterministic_on_the_shipped_corpus():
    """Two builds give the same graph (faiss's parallel batch add did not: 1 build in 3 missed a neighbour, ADR 0152)."""
    faiss = pytest.importorskip("faiss")
    from test_knowledge_corpus import DOCS
    from synapse.knowledge.index import _build_ann
    vectors = Index.build(load_corpus(DOCS, count_words), FakeEmbedder())._matrix
    graphs = [faiss.vector_to_array(_build_ann("hnsw", AnnParams(), vectors).hnsw.neighbors) for _ in range(5)]
    assert all(np.array_equal(graphs[0], g) for g in graphs[1:])


def test_default_index_is_exact_and_never_loads_faiss(tmp_path):
    index = Index.build(corpus(tmp_path), FakeEmbedder())
    index.vector("complaint", "unverified")
    assert index._index_type == "flat" and index._ann_cache == {}


def test_unknown_index_type_refused(tmp_path):
    with pytest.raises(ValueError):
        Index.build(corpus(tmp_path), FakeEmbedder(), "annoy")
    with pytest.raises(ValidationError):
        AnnParams(nprobe=0)


# --- the settings

def test_defaults_equal_todays_behaviour():
    s = RetrievalSettings()
    assert (s.top_k, s.temperature, s.top_p, s.citation_required) == (search.TOP_K, None, None, True) and s.model_kwargs() == {}


@pytest.mark.parametrize("bad", [{"top_k": 0}, {"top_k": 7}, {"temperature": 1.5}, {"top_p": 0}, {"temperature": .2, "top_p": .9}, {"x": 1}])
def test_bad_settings_refused(bad):
    with pytest.raises(ValidationError):
        RetrievalSettings(**bad)


def test_settings_file_loads_and_validates(tmp_path):
    f = tmp_path / "s.json"
    f.write_text('{"cards": {"top_k": 1, "temperature": 0.2}}')
    assert load_settings(f)["cards"].model_kwargs() == {"temperature": 0.2}
    f.write_text('{"cards": {"top_k": 99}}')
    with pytest.raises(ValidationError):
        load_settings(f)


def _client(tmp_path, monkeypatch, settings):
    drop_floor_for_fake_scores(monkeypatch)
    monkeypatch.setattr(search, "GATE_THRESHOLD", 0.0)
    monkeypatch.setattr(search, "METHOD", "fused")
    monkeypatch.setattr(search, "GATE_SIGNAL", "cosine_top")
    return TestClient(create_app(index=Index.build(corpus(tmp_path), FakeEmbedder()), callstate=FakeCallState(), settings=settings))


def _post(c, agent):
    return c.post("/search", json={"call_id": "u", "query": "lost card complaint rate loans", "tier": "unverified"},
                  headers={**auth("u"), "X-Synapse-Agent": agent}).json()


def test_service_applies_top_k_and_scope_per_agent(tmp_path, monkeypatch):
    c = _client(tmp_path, monkeypatch, {"cards": RetrievalSettings(top_k=1, temperature=0.2, citation_required=False)})
    cards, loans = _post(c, "cards"), _post(c, "loans")
    assert len(cards["passages"]) == 1 and len(loans["passages"]) == 2   # top_k 1 for cards, the default 3 caps loans at what it can see
    assert cards["settings"] == {"temperature": 0.2, "citation_required": False}
    assert loans["settings"] == {"citation_required": True}
    assert {p["passage_id"] for p in loans["passages"]} <= {"policy-shared#0", "loans-only#0"}


def test_invalid_agent_header_sees_shared_only(tmp_path, monkeypatch):
    c = _client(tmp_path, monkeypatch, {})
    for bad in ("Cards", "cards;x", "cards loans", "../cards", "c" * 41, "1cards"):
        got = {p["passage_id"] for p in _post(c, bad)["passages"]}
        assert got == {"policy-shared#0"}, bad


def test_search_is_logged_with_scope_and_top_k(tmp_path, monkeypatch, caplog):
    c = _client(tmp_path, monkeypatch, {})
    with caplog.at_level("INFO", logger="synapse.knowledge"):
        _post(c, "cards")
    assert "scope=cards top_k=3" in caplog.text and "lost card" not in caplog.text


# --- citation_required

VIS = {1: dict(passage_id="d#0", document="Doc", effective_date="2026-01-01", text="Freeze a lost card in the app.")}


def run(text, **kw):
    c = KnowledgeCheck(VIS, refusal="REFUSAL", partial="PARTIAL", disclosure="ADVICE", source=source_line, **kw)
    return "".join(collect(checked_text(agen([text]), [c])))


def test_citation_required_refuses_an_uncited_answer():
    assert run("You can freeze a lost card in the app.", citation_required=True) == "REFUSAL"
    assert run("You can freeze a lost card in the app.") == "REFUSAL"   # the default


def test_citation_not_required_lets_figure_free_text_through_but_never_a_figure():
    assert run("You can freeze a lost card in the app.", citation_required=False) == "You can freeze a lost card in the app."
    assert run("A replacement costs £15.", citation_required=False) == "REFUSAL"


# --- the settings file is re-read when it changes (no restart)

def _file_client(tmp_path, monkeypatch, body):
    f = tmp_path / "ks.json"
    f.write_text(body)
    monkeypatch.setenv("KNOWLEDGE_SETTINGS", str(f))
    calls = []
    import synapse.knowledge.app as appmod
    real = appmod.load_settings
    monkeypatch.setattr(appmod, "load_settings", lambda *a: (calls.append(1), real(*a))[1])
    return _client(tmp_path, monkeypatch, None), f, calls


def _rewrite(f, body, ns):
    f.write_text(body)
    os.utime(f, ns=(ns, ns))


def test_unchanged_file_is_not_reloaded(tmp_path, monkeypatch):
    c, f, calls = _file_client(tmp_path, monkeypatch, '{"cards": {"top_k": 1}}')
    for _ in range(3):
        assert len(_post(c, "cards")["passages"]) == 1
    assert len(calls) == 1   # the startup load only


def test_changed_file_takes_effect_on_next_search(tmp_path, monkeypatch):
    c, f, calls = _file_client(tmp_path, monkeypatch, '{"cards": {"top_k": 1}}')
    assert len(_post(c, "cards")["passages"]) == 1
    _rewrite(f, '{"cards": {"top_k": 2}}', 5_000_000_000)
    assert len(_post(c, "cards")["passages"]) == 2
    _post(c, "cards")
    assert len(calls) == 2   # one reload, not one per call


def test_bad_file_keeps_old_value_and_logs_fixed_warning(tmp_path, monkeypatch, caplog):
    c, f, calls = _file_client(tmp_path, monkeypatch, '{"cards": {"top_k": 1}}')
    for n, bad in enumerate(('{"cards": {"top_k": 99, "secret-marker": 1}', '{"cards": {"top_k": 99}}'), 1):
        _rewrite(f, bad, 5_000_000_000 * n)
        with caplog.at_level("WARNING", logger="synapse.knowledge"):
            assert len(_post(c, "cards")["passages"]) == 1
    assert "code=settings_reload_invalid" in caplog.text and "secret-marker" not in caplog.text and "99" not in caplog.text
    n = len(calls)
    _post(c, "cards")
    assert len(calls) == n   # a bad file is not retried per call


def test_missing_file_keeps_old_value(tmp_path, monkeypatch):
    c, f, calls = _file_client(tmp_path, monkeypatch, '{"cards": {"top_k": 1}}')
    f.unlink()
    assert len(_post(c, "cards")["passages"]) == 1
    assert len(calls) == 1
