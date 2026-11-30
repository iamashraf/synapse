"""Designer insights (read only): GET /api/insights/agents (what needs attention per agent, from the prompt registry, call-state's
usage read and the console's own feedback and scorecards) and GET /api/insights/knowledge-misses (the knowledge service's
counts by reason and tag; question text only for a holder of answer.read). One new permission, insights.read."""
import json

import httpx
import pytest

from console_fixtures import CALL, PW, calls_env
from synapse.console.answers_api import AnswersConfig
from synapse.console.routes_table import ROLE_PERMISSIONS
from test_prompt_states import candidate

AGENTS = "/api/insights/agents"
MISSES = "/api/insights/knowledge-misses"
USAGE = {"running": {"lost_card": "v001"}, "items": [
    {"agent": "lost_card", "version": "v001", "calls": 12, "refused": 3, "handoffs": 2, "guard_flags": 1, "to_person": 1,
     "ended": {"hangup": 10, "closed": 2, "expired": 0}, "examples": [], "call_ids": [CALL]}]}
SUMMARY = {"days": 14, "total": 3, "by_reason": {"not_in_corpus": 2, "partial": 1}, "by_tag": {"fees": 2, "cards": 1}, "rows": [
    {"answer_id": "a" * 32, "agent": "products_loans", "reason": "not_in_corpus", "sub": None, "tags": ["fees"], "gate_score": 0.2,
     "created_at": "2026-11-28T10:00:00Z", "question": "what is the swift fee", "repeats": 2}]}


class Upstream:
    def __init__(self):
        self.seen = []
        self.body = SUMMARY
        self.status = 200
        self.client = httpx.AsyncClient(base_url="http://knowledge", transport=httpx.MockTransport(self))

    def __call__(self, req):
        self.seen.append(req)
        return httpx.Response(self.status, content=json.dumps(self.body))


@pytest.fixture
def up():
    return Upstream()


@pytest.fixture
def env(tmp_path, up):
    e = calls_env(tmp_path, answers=AnswersConfig(up.client))
    candidate(e.prompts)   # lost_card v002 waits beside the active v001
    e.cs.usage = USAGE
    e.app.state.ctx.users.add_user("root", PW, "superuser")
    e.root_client = e.session("root")
    return e


def test_the_grant_reaches_supervisor_admin_and_superuser_and_never_an_agent():
    held = {r for r, perms in ROLE_PERMISSIONS.items() if "insights.read" in perms}
    assert {"supervisor", "admin", "superuser"} <= held and "agent" not in held


@pytest.mark.parametrize("path", (AGENTS, MISSES))
def test_agent_role_and_anonymous_are_refused_before_any_read(env, up, path):
    n = len(env.cs.requests)
    assert env.agent.get(path).status_code == 403
    anon = env.session("alice")
    anon.cookies.clear()
    assert anon.get(path).status_code == 401
    assert len(up.seen) == 0 and len(env.cs.requests) == n


def test_agents_row_has_counts_attention_and_no_text(env):
    env.sup.post("/api/prompts/lost_card/versions/v001/feedback", json={"code": "too_long", "note": "read the table", "improve": True}, headers=env.sup.h)
    rows = {a["agent"]: a for a in env.sup.get(AGENTS).json()["agents"]}
    lc = rows["lost_card"]
    assert (lc["active"], lc["running"], lc["pending_rollout"], lc["candidates"]) == ("v001", "v001", False, 1)
    assert lc["evidence"] == {"calls": 12, "refused": 3, "handoffs": 2, "guard_flags": 1, "to_person": 1}
    assert lc["feedback"] == {"total": 1, "improve": 1}
    assert lc["attention"] == ["candidate_waiting", "improve_flagged"]
    assert "read the table" not in json.dumps(rows)   # no feedback text, no caller text, no call ids
    assert CALL not in json.dumps(rows)
    body = env.sup.get(AGENTS).json()
    assert body["evidence"] == "ok" and body["window"] == "recent"


def test_worst_first_and_an_agent_with_nothing_to_act_on_has_no_reasons(env):
    out = env.admin.get(AGENTS).json()["agents"]
    assert out[0]["agent"] == "lost_card"   # the only one with a candidate
    assert all(a["attention"] == [] for a in out[1:])
    assert [len(a["attention"]) for a in out] == sorted((len(a["attention"]) for a in out), reverse=True)


def test_admin_superuser_and_supervisor_all_read_it_and_it_writes_no_audit_row(env):
    n = len(env.audit.rows)
    for who in (env.admin, env.sup, env.root_client):
        assert who.get(AGENTS).status_code == 200
    assert len(env.audit.rows) == n


def test_usage_down_is_a_flag_not_an_error(env):
    env.cs.usage = None   # call-state answers with a bad shape
    out = env.sup.get(AGENTS).json()
    assert out["evidence"] == "unavailable" and all(a["evidence"] is None for a in out["agents"])


def test_misses_for_a_supervisor_include_the_masked_question(env, up):
    r = env.sup.get(MISSES + "?agent=products_loans&reason=not_in_corpus")
    assert r.status_code == 200
    body = r.json()
    assert body["by_reason"] == {"not_in_corpus": 2, "partial": 1} and body["by_tag"] == {"fees": 2, "cards": 1} and body["days"] == 14
    assert body["rows"][0]["question"] == "what is the swift fee" and body["rows"][0]["repeats"] == 2
    assert dict(up.seen[-1].url.params) == {"agent": "products_loans", "reason": "not_in_corpus"} and up.seen[-1].url.path == "/answers/misses"


@pytest.mark.parametrize("who", ("admin", "root_client"))
def test_misses_for_admin_and_superuser_carry_counts_reasons_and_tags_only(env, who):
    body = getattr(env, who).get(MISSES).json()
    assert body["total"] == 3 and body["by_tag"] == {"fees": 2, "cards": 1}
    assert all(r["question"] is None for r in body["rows"]) and "swift fee" not in json.dumps(body)


def test_misses_closed_enums_a_bad_filter_and_dropped_keys(env, up):
    assert env.sup.get(MISSES + "?reason=nope").status_code == 422
    assert env.sup.get(MISSES + "?agent=Bad%20Name").status_code == 422
    up.body = {**SUMMARY, "secret": "x", "rows": [{**SUMMARY["rows"][0], "call_id": "c" * 32, "reason": "made_up"}]}
    assert env.sup.get(MISSES).status_code == 503   # an upstream value outside the closed list is a fixed 503, never passed on
    up.body = {**SUMMARY, "secret": "x", "rows": [{**SUMMARY["rows"][0], "call_id": "c" * 32, "question": "card 4929 1234 5678 9012"}]}
    r = env.sup.get(MISSES)
    assert "secret" not in r.json() and "call_id" not in r.json()["rows"][0] and "9012" not in r.text


def test_misses_upstream_down_is_one_fixed_503_and_unconfigured_is_503(env, up, tmp_path):
    up.status = 500
    r = env.sup.get(MISSES)
    assert r.status_code == 503 and r.json()["error"]["code"] == "dependency_down"
    bare = calls_env(tmp_path / "bare")
    bare.app.state.ctx.users.add_user("root2", PW, "superuser")
    assert bare.session("root2").get(MISSES).json()["error"]["code"] == "not_configured"
