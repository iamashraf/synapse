"""The console's "propose improvement": a designer queues the findings, studio-assistant claims them, rewrites the prompt and
posts a gated candidate. The request is refused for other roles and for the worker, and one is open per agent at a time."""
import json
from types import SimpleNamespace

import pytest

from synapse.studio import improve as studio_agent
from synapse.studio import seed
from test_studio_service import NOW, Env

NAME = "lost_card"
PATH = f"/agents/{NAME}/proposal/request"
FINDINGS = ["Measure latency_p95 missed: 4.2 against target 3 over 3 calls.", "Reviewer (quality 2): the agent talked too long."]


def client(reply=None):
    seen = []

    def create(purpose, *, max_tokens, system, messages):
        seen.append(messages[0]["content"])
        text = reply if reply is not None else json.dumps({"role": "You help with lost cards.", "style": "Be brief.",
                                                           "reason": "replies ran long"})
        return SimpleNamespace(content=[SimpleNamespace(type="text", text=text)])

    return SimpleNamespace(create=create, seen=seen)


def env_with_seed(tmp_path, monkeypatch):
    env = Env(tmp_path, monkeypatch)
    seed.seed(env.app.state.studio)
    return env


def test_a_request_is_claimed_once_and_ends_as_a_gated_candidate(tmp_path, monkeypatch):
    env = env_with_seed(tmp_path, monkeypatch)
    live = env.app.state.studio.store.active_version("agent", NAME)
    r = env.staff("POST", PATH, json={"findings": FINDINGS})
    assert r.status_code == 202 and r.json() == {"agent": NAME, "state": "queued"}, r.text
    assert env.staff("POST", PATH, json={"findings": FINDINGS}).status_code == 409  # one open request per agent
    c = client()
    assert studio_agent.work_once(env.studio, lambda: c)
    assert "talked too long" in c.seen[0] and "latency_p95" in c.seen[0] and "<untrusted" in c.seen[0]
    assert not studio_agent.work_once(env.studio, lambda: c)  # nothing left
    v = env.app.state.studio.store.latest_version("agent", NAME)
    assert v.state == "candidate" and v.parent == live.version and v.created_by == "improvement-loop"
    assert env.app.state.studio.store.active_version("agent", NAME).sha256 == live.sha256  # nothing released
    rows = [m for m in env.chain.rows if m.action == "studio.propose_request"]
    assert {m.reason for m in rows} >= {"job queued", "job claimed", "job done"} and any(m.subject.user == "adm-0101" for m in rows)


def test_a_failed_rewrite_is_reported_and_a_new_request_is_taken(tmp_path, monkeypatch):
    env = env_with_seed(tmp_path, monkeypatch)
    before = env.app.state.studio.store.latest_version("agent", NAME).version
    assert env.staff("POST", PATH, json={"findings": FINDINGS}).status_code == 202
    assert studio_agent.work_once(env.studio, lambda: client("not json"))
    assert env.app.state.studio.store.latest_version("agent", NAME).version == before
    assert "job unavailable" in {m.reason for m in env.chain.rows if m.action == "studio.propose_request"}
    assert env.staff("POST", PATH, json={"findings": FINDINGS}).status_code == 202


def test_only_a_designer_or_admin_asks_and_the_body_is_bounded(tmp_path, monkeypatch):
    env = env_with_seed(tmp_path, monkeypatch)
    for role in ("supervisor", "auditor", "operator"):
        r = env.http.post(env_path(PATH), json={"findings": FINDINGS},
                          headers={"x-peer": "staff-gateway", "x-test-staff": f"adm-0107;{role};{NOW}"})
        assert r.status_code == 403, role
    assert env.machine("POST", PATH, json={"findings": FINDINGS}).status_code in (401, 403)  # never the worker itself
    for bad in ([], ["x" * 401], ["ok"] * 21):
        assert env.staff("POST", PATH, json={"findings": bad}).status_code == 422
    assert env.staff("POST", "/agents/no_such_agent/proposal/request", json={"findings": FINDINGS}).status_code == 404


def test_the_worker_claim_is_for_the_assistant_only(tmp_path, monkeypatch):
    env = env_with_seed(tmp_path, monkeypatch)
    assert env.staff("POST", PATH, json={"findings": FINDINGS}).status_code == 202
    assert env.machine("POST", "/jobs/claim", peer="staff-gateway", json={"kind": "agent_proposal"}).status_code in (401, 403)
    job = env.machine("POST", "/jobs/claim", json={"kind": "agent_proposal"}).json()["job"]
    assert job == {"id": f"agent_proposal:{NAME}", "name": NAME, "findings": FINDINGS}


def env_path(p):
    from synapse.studio.routes import BASE
    return BASE + p


def test_a_reply_of_the_wrong_shape_is_asked_for_again_once():
    replies = iter(["[1, 2]", json.dumps({"role": "r", "style": "s", "tool_notes": {}, "reason": "ok"})])
    calls = []

    def create(purpose, *, max_tokens, system, messages):
        calls.append(1)
        return SimpleNamespace(content=[SimpleNamespace(type="text", text=next(replies))])

    got, reason = studio_agent.rewrite(SimpleNamespace(create=create), {"purpose": "p", "prompt": {}}, ["f"])
    assert got == {"role": "r", "style": "s", "tool_notes": {}} and reason == "ok" and len(calls) == 2
    replies = iter(["[1]", "{\"role\": \"x\"}"])
    with pytest.raises(ValueError):
        studio_agent.rewrite(SimpleNamespace(create=create), {"purpose": "p", "prompt": {}}, ["f"])
