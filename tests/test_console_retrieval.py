"""Per-scope retrieval settings through the real console routes: admin-only, bounded, audited, written for the knowledge service."""
import json

import pytest

from console_fixtures import Env
from synapse.console.retrieval_api import RetrievalConfig
from synapse.knowledge.settings import load_settings

URL = "/api/retrieval/settings"
OK = {"top_k": 4, "temperature": 0.2, "top_p": None, "method": "fused", "min_score": None, "answer_cache": True, "cache_similarity": 0.95}
CHUNKING = {"chunk_tokens": 320, "chunk_overlap": 60, "embedding": "bge-small-en-v1.5"}


@pytest.fixture
def env(tmp_path):
    return Env(tmp_path, retrieval=RetrievalConfig(tmp_path / "knowledge_settings.json", sampling=True))


@pytest.fixture
def claude(tmp_path):
    return Env(tmp_path, retrieval=RetrievalConfig(tmp_path / "knowledge_settings.json"))


def put(c, scope="general_help", **over):
    return c.put(f"{URL}/{scope}", json={**OK, **over}, headers=c.h)


def rows(env):
    return [(r["action"], r["resource"], r["outcome"], r["reason"]) for r in env.audit.rows if r["action"].startswith("retrieval.")]


def test_get_lists_both_knowledge_scopes_with_defaults(env):
    body = env.admin.get(URL).json()
    assert [i["scope"] for i in body["items"]] == ["general_help", "products_loans"]
    assert body["items"][0]["settings"] == {"top_k": 3, "temperature": None, "top_p": None, "method": "fused", "min_score": None, "answer_cache": True, "cache_similarity": 0.95, **CHUNKING}
    assert body["sampling"] is True and "bge-small-en-v1.5" in body["embeddings"]


def test_get_says_when_the_model_refuses_sampling(claude):
    assert claude.admin.get(URL).json()["sampling"] is False


@pytest.mark.parametrize("over", [dict(temperature=0.2), dict(temperature=None, top_p=0.9), dict(temperature=0.0)])
def test_sampling_refused_for_a_model_that_rejects_it(claude, tmp_path, over):
    r = put(claude.admin, **over)
    assert r.status_code == 422 and r.json()["error"]["code"] == "sampling_unsupported"
    assert "temperature" in r.json()["error"]["message"].lower()
    assert not (tmp_path / "knowledge_settings.json").exists()
    assert rows(claude)[-1] == ("retrieval.update", "scope:general_help", "refused", "sampling_unsupported")


def test_without_sampling_the_rest_still_saves_and_clears_an_old_value(claude, tmp_path):
    p = tmp_path / "knowledge_settings.json"
    p.write_text(json.dumps({"general_help": {"top_k": 3, "temperature": 0.3}}))
    assert claude.admin.get(URL).json()["items"][0]["settings"]["temperature"] == 0.3
    assert put(claude.admin, temperature=None).status_code == 200
    assert load_settings(p)["general_help"].temperature is None


def test_put_is_stored_where_the_service_reads_it_and_listed(env, tmp_path):
    assert put(env.admin).status_code == 200
    assert load_settings(tmp_path / "knowledge_settings.json")["general_help"].top_k == 4
    assert env.admin.get(URL).json()["items"][0]["settings"] == {**OK, **CHUNKING}


def test_put_keeps_other_scopes(env, tmp_path):
    put(env.admin, "general_help")
    put(env.admin, "products_loans", top_k=5)
    got = load_settings(tmp_path / "knowledge_settings.json")
    assert (got["general_help"].top_k, got["products_loans"].top_k) == (4, 5)


@pytest.mark.parametrize("who", ["sup", "agent"])
def test_non_admin_cannot_read_or_write(env, tmp_path, who):
    c = getattr(env, who)
    assert c.get(URL).status_code == 403 and put(c).status_code == 403
    assert not (tmp_path / "knowledge_settings.json").exists()


@pytest.mark.parametrize("over", [dict(top_k=0), dict(top_k=7), dict(temperature=1.1), dict(temperature=-0.1),
                                  dict(top_p=0.0, temperature=None), dict(top_p=1.5, temperature=None),
                                  dict(top_p=0.5), dict(top_k="3"), dict(extra=1)])
def test_out_of_range_or_malformed_is_422_and_stores_nothing(env, tmp_path, over):
    assert put(env.admin, **over).status_code == 422
    assert not (tmp_path / "knowledge_settings.json").exists()


def test_bounds_edges_accepted(env):
    assert put(env.admin, top_k=1, temperature=0.0).status_code == 200
    assert put(env.admin, top_k=6, temperature=1.0).status_code == 200
    assert put(env.admin, temperature=None, top_p=1.0).status_code == 200


def test_unknown_scope_404(env):
    assert put(env.admin, "lost_card").status_code == 404


def test_a_new_agent_that_searches_knowledge_is_a_scope(tmp_path):
    from dataclasses import replace
    from seeded import CATALOGUE

    async def cat(request, who):
        return replace(CATALOGUE, tools=tuple(replace(x, agents=x.agents | {"mortgages"}) if x.searches else x
                                              for x in CATALOGUE.tools))
    e = Env(tmp_path, retrieval=RetrievalConfig(tmp_path / "k.json", catalogue=cat))
    assert [i["scope"] for i in e.admin.get(URL).json()["items"]] == ["general_help", "mortgages", "products_loans"]
    assert put(e.admin, "mortgages", temperature=None).status_code == 200


def test_change_is_audited_attempt_then_success(env):
    put(env.admin)
    assert rows(env) == [("retrieval.update", "scope:general_help", "attempt", "ok"), ("retrieval.update", "scope:general_help", "success", "ok")]


def test_audit_failure_stores_nothing(env, tmp_path):
    env.audit.fail = True
    assert put(env.admin).status_code == 503
    assert not (tmp_path / "knowledge_settings.json").exists()


def test_not_configured_is_503(tmp_path):
    e = Env(tmp_path, retrieval=RetrievalConfig(None))
    assert e.admin.get(URL).status_code == 503 and put(e.admin, temperature=None).status_code == 503


def test_bad_existing_file_refuses_to_overwrite(env, tmp_path):
    p = tmp_path / "knowledge_settings.json"
    p.write_text(json.dumps({"general_help": {"top_k": 99}}))
    assert put(env.admin).status_code == 503 and "99" in p.read_text()


def test_there_is_no_citation_switch_to_send(env, tmp_path):
    assert put(env.admin, citation_required=False).status_code == 422
    assert not (tmp_path / "knowledge_settings.json").exists()


def test_every_reason_the_retrieval_route_audits_is_a_registered_code():
    import ast
    import inspect
    from synapse.console import retrieval_api
    from synapse.console.audit import REASONS
    calls = [n for n in ast.walk(ast.parse(inspect.getsource(retrieval_api)))
             if isinstance(n, ast.Call) and getattr(n.func, "id", None) == "audit"]
    emitted = {n.args[5].value for n in calls}
    assert len(calls) == 4 and emitted >= {"ok", "sampling_unsupported", "embedding_unknown"}
    assert emitted <= REASONS


def test_chunking_change_is_stored_and_flagged_for_reindex(env, tmp_path):
    r = put(env.admin, chunk_tokens=200, chunk_overlap=40)
    assert r.status_code == 200 and r.json()["reindex"] is True
    assert load_settings(tmp_path / "knowledge_settings.json")["general_help"].index_profile == (200, 40, "bge-small-en-v1.5")
    assert put(env.admin, chunk_tokens=200, chunk_overlap=40, top_k=5).json()["reindex"] is False   # same profile: nothing to rebuild


def test_default_chunking_needs_no_reindex(env):
    assert put(env.admin).json()["reindex"] is False


@pytest.mark.parametrize("over", [dict(chunk_tokens=63), dict(chunk_tokens=481), dict(chunk_overlap=-1), dict(chunk_tokens=100, chunk_overlap=51),
                                  dict(embedding="../x"), dict(embedding="")])
def test_bad_chunking_is_refused(env, tmp_path, over):
    assert put(env.admin, **over).status_code == 422
    assert not (tmp_path / "knowledge_settings.json").exists()


def test_an_embedding_model_that_is_not_installed_is_refused(env, tmp_path):
    r = put(env.admin, embedding="nope")
    assert r.status_code == 422 and r.json()["error"]["code"] == "embedding_unknown"
    assert rows(env)[-1] == ("retrieval.update", "scope:general_help", "refused", "embedding_unknown")
    assert not (tmp_path / "knowledge_settings.json").exists()


def test_two_saves_at_once_both_land(env, tmp_path, monkeypatch):
    import threading
    import time

    from synapse.console import retrieval_api
    real = retrieval_api.load_settings
    monkeypatch.setattr(retrieval_api, "load_settings", lambda p: (lambda got: (time.sleep(0.3), got)[1])(real(p)))  # a slow read lets a second save interleave
    (tmp_path / "knowledge_settings.json").write_text("{}")
    ts = [threading.Thread(target=put, args=(env.admin, s)) for s in ("general_help", "products_loans")]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert set(load_settings(tmp_path / "knowledge_settings.json")) == {"general_help", "products_loans"}


def test_a_failed_write_leaves_no_temp_file(env, tmp_path, monkeypatch):
    from synapse.console import retrieval_api
    monkeypatch.setattr(retrieval_api.json, "dump", lambda *a, **k: (_ for _ in ()).throw(OSError("disk full")))
    try:
        put(env.admin)
    except OSError:
        pass
    assert [p.name for p in tmp_path.iterdir() if p.name.startswith(".ks-")] == []
