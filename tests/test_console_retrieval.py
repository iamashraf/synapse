"""Per-scope retrieval settings through the real console routes: admin-only, bounded, audited, written for the knowledge service."""
import json

import pytest

from console_fixtures import Env
from synapse.console.retrieval_api import RetrievalConfig
from synapse.knowledge.settings import load_settings

URL = "/api/retrieval/settings"
OK = {"top_k": 4, "temperature": 0.2, "top_p": None, "citation_required": True}


@pytest.fixture
def env(tmp_path):   # a model that accepts temperature and top_p (a local one)
    return Env(tmp_path, retrieval=RetrievalConfig(tmp_path / "knowledge_settings.json", sampling=True))


@pytest.fixture
def claude(tmp_path):   # the default: the model that answers knowledge questions refuses temperature and top_p
    return Env(tmp_path, retrieval=RetrievalConfig(tmp_path / "knowledge_settings.json"))


def put(c, scope="general_help", **over):
    return c.put(f"{URL}/{scope}", json={**OK, **over}, headers=c.h)


def rows(env):
    return [(r["action"], r["resource"], r["outcome"], r["reason"]) for r in env.audit.rows if r["action"].startswith("retrieval.")]


def test_get_lists_both_knowledge_scopes_with_defaults(env):
    body = env.admin.get(URL).json()
    assert [i["scope"] for i in body["items"]] == ["general_help", "products_loans"]
    assert body["items"][0]["settings"] == {"top_k": 3, "temperature": None, "top_p": None, "citation_required": True}
    assert body["items"][1]["citation_locked"] is True and body["items"][0]["citation_locked"] is False
    assert body["sampling"] is True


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
    p.write_text(json.dumps({"general_help": {"top_k": 3, "temperature": 0.3}}))   # an old file still loads
    assert claude.admin.get(URL).json()["items"][0]["settings"]["temperature"] == 0.3
    assert put(claude.admin, temperature=None).status_code == 200
    assert load_settings(p)["general_help"].temperature is None


def test_put_is_stored_where_the_service_reads_it_and_listed(env, tmp_path):
    assert put(env.admin).status_code == 200
    assert load_settings(tmp_path / "knowledge_settings.json")["general_help"].top_k == 4
    assert env.admin.get(URL).json()["items"][0]["settings"] == OK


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


def test_citation_cannot_be_switched_off_for_the_financial_scope(env, tmp_path):
    r = put(env.admin, "products_loans", citation_required=False)
    assert r.status_code == 422 and r.json()["error"]["code"] == "citation_mandatory"
    assert not (tmp_path / "knowledge_settings.json").exists()
    assert rows(env)[-1] == ("retrieval.update", "scope:products_loans", "refused", "citation_mandatory")
    assert put(env.admin, "general_help", citation_required=False).status_code == 200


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


def test_citation_check_comes_before_the_store_read(tmp_path):
    e = Env(tmp_path, retrieval=RetrievalConfig(None))   # unconfigured store: validation still answers first
    r = put(e.admin, "products_loans", citation_required=False)
    assert r.status_code == 422 and r.json()["error"]["code"] == "citation_mandatory"
    assert rows(e)[-1] == ("retrieval.update", "scope:products_loans", "refused", "citation_mandatory")


def test_refused_citation_off_is_422_and_written_by_the_real_audit_writer(tmp_path):
    from console_fixtures import Clock
    from synapse.console.audit import JsonlAudit
    path = tmp_path / "real_audit.jsonl"
    e = Env(tmp_path, retrieval=RetrievalConfig(tmp_path / "knowledge_settings.json"), audit=JsonlAudit(path, Clock()))
    r = put(e.admin, "products_loans", citation_required=False)
    assert r.status_code == 422 and r.json()["error"]["code"] == "citation_mandatory"
    assert json.loads(path.read_text().splitlines()[-1])["reason"] == "citation_mandatory"


def test_every_reason_the_retrieval_route_audits_is_a_registered_code():
    import ast
    import inspect
    from synapse.console import retrieval_api
    from synapse.console.audit import REASONS
    calls = [n for n in ast.walk(ast.parse(inspect.getsource(retrieval_api)))
             if isinstance(n, ast.Call) and getattr(n.func, "id", None) == "audit"]
    emitted = {n.args[5].value for n in calls}   # audit(ctx, actor, action, resource, outcome, reason)
    assert len(calls) == 4 and emitted >= {"ok", "citation_mandatory", "sampling_unsupported"}
    assert emitted <= REASONS
