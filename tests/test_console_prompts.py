"""Prompts screen routes through the real app: reads, feedback, and the person-gated release (step-up, gate re-check,
second person for safety-critical versions, rollback), audit rows and the registry transitions."""
import json

import pytest

from console_fixtures import CALL, PW, calls_env
from synapse.console import prompts_api
from synapse.prompts.registry import VersionEntry, load_registry, raw_sha256
from synapse.prompts.states import record_gate
from test_prompt_states import candidate, gate_for

A = "/api/prompts"
V2 = f"{A}/lost_card/versions/v002"


@pytest.fixture
def env(tmp_path):
    e = calls_env(tmp_path)
    candidate(e.prompts)
    return e


def gated(env):
    record_gate("lost_card", "v002", gate_for(env.prompts), root=env.prompts)


def ifm(env, v="v002"):
    return {"If-Match": f'"{raw_sha256("lost_card", v, env.prompts)}"'}


def stepped(env, c, path, body, headers):
    """Send, pay the step-up challenge with the password, send the same bytes again."""
    r = c.post(path, json=body, headers={**c.h, **headers})
    assert r.status_code == 403 and r.json()["error"]["code"] == "step_up_required", r.text
    ch = r.json()["error"]["details"]["challenge"]
    assert c.post("/api/studio/stepup", json={"password": PW, "challenge": ch}, headers=c.h).status_code == 200
    return c.post(path, json=body, headers={**c.h, **headers})


def state(env, v):
    return load_registry(env.prompts).agents["lost_card"].versions[v].state


def test_reads_list_versions_with_state_gate_and_evidence(env):
    gated(env)
    env.cs.usage = {"running": {"lost_card": "v001"}, "items": [
        {"agent": "lost_card", "version": "v001", "calls": 3, "refused": 1, "handoffs": 2, "guard_flags": 0, "to_person": 1,
         "ended": {"hangup": 2, "closed": 1, "expired": 0}, "examples": [{"call_id": CALL, "marks": ["refused"]}], "call_ids": [CALL]}]}
    lst = env.sup.get(A).json()
    lc = next(a for a in lst["agents"] if a["agent"] == "lost_card")
    assert (lc["active"], lc["running"], lc["pending_rollout"], lc["candidates"], lst["evidence"]) == ("v001", "v001", False, 1, "ok")
    d = env.sup.get(f"{A}/lost_card").json()
    v2, v1 = d["versions"]
    assert (v2["version"], v2["state"], v2["parent"], v2["promote"], v2["gate"]["decision"]) == ("v002", "candidate", "v001", {"ok": True, "reason": None}, "promote")
    assert v1["evidence"]["calls"] == 3 and v1["evidence"]["examples"][0]["call_id"] == CALL and v1["models_passed"]
    assert d["health"] == "ok" and d["rollback"]["ok"] is False and v2["evidence"] is None
    assert env.agent.get(A).status_code == 403


def test_the_version_view_carries_the_parent_run_beside_the_candidate_run(env):
    cases = [{"id": "01", "outcome": "pass", "tokens": 9}]
    record_gate("lost_card", "v002", gate_for(env.prompts, cases=cases, parent_checks="pass",
                                              parent_cases=[{"id": "01", "outcome": "soft_fail", "tokens": 11, "replies": ["x"]}]),
                root=env.prompts)
    v2 = env.sup.get(f"{A}/lost_card").json()["versions"][0]
    assert (v2["gate"]["parent_checks"], v2["gate"]["cases"], v2["gate"]["parent_cases"]) == (
        "pass", cases, [{"id": "01", "outcome": "soft_fail", "tokens": 11}])


def test_promote_is_disabled_without_recorded_gate_and_says_why(env):
    v2 = env.admin.get(f"{A}/lost_card").json()["versions"][0]
    assert v2["promote"]["ok"] is False and "no recorded gate" in v2["promote"]["reason"]
    r = env.admin.post(f"{V2}/promote", json={"reason": "ready"}, headers={**env.admin.h, **ifm(env)})
    assert r.status_code == 409 and r.json()["error"]["code"] == "gate_refused"
    assert state(env, "v002") == "candidate"


def test_promote_needs_step_up_for_this_request_then_releases_and_audits(env):
    gated(env)
    body = {"reason": "callers asked twice; card 4929 3847 5566 7788"}
    r = stepped(env, env.admin, f"{V2}/promote", body, ifm(env))
    assert r.status_code == 200 and r.json()["status"] == "released", r.text
    assert (state(env, "v002"), state(env, "v001")) == ("active", "retired")
    t = load_registry(env.prompts).agents["lost_card"].transitions
    assert any(x.version == "v002" and x.to_state == "active" and x.reason.startswith("console release by adm-") for x in t)
    assert "4929" not in (env.prompts / "registry.json").read_text()
    rel = env.admin.get(f"{A}/lost_card").json()
    assert rel["releases"][0]["action"] == "promote" and rel["releases"][0]["to_version"] == "v002" and rel["pending_rollout"] is None
    assert ("prompts.promote", "success", "ok", "admin") in [(x["action"], x["outcome"], x["reason"], x.get("role")) for x in env.audit.rows]


def test_supervisor_cannot_promote_and_a_wrong_if_match_is_refused(env):
    gated(env)
    assert env.sup.post(f"{V2}/promote", json={"reason": "ready"}, headers={**env.sup.h, **ifm(env)}).status_code == 403
    assert env.admin.post(f"{V2}/promote", json={"reason": "ready"}, headers=env.admin.h).status_code == 428
    r = env.admin.post(f"{V2}/promote", json={"reason": "ready"}, headers={**env.admin.h, "If-Match": '"' + "0" * 64 + '"'})
    assert r.status_code == 412
    assert env.admin.post(f"{V2}/promote", json={"reason": "ready", "held_out": "pass"}, headers={**env.admin.h, **ifm(env)}).status_code == 422


def test_a_grant_for_one_body_does_not_pay_for_another(env):
    gated(env)
    r = env.admin.post(f"{V2}/promote", json={"reason": "first"}, headers={**env.admin.h, **ifm(env)})
    ch = r.json()["error"]["details"]["challenge"]
    env.admin.post("/api/studio/stepup", json={"password": PW, "challenge": ch}, headers=env.admin.h)
    r = env.admin.post(f"{V2}/promote", json={"reason": "other words"}, headers={**env.admin.h, **ifm(env)})
    assert r.status_code == 403 and state(env, "v002") == "candidate"


def test_safety_critical_needs_a_second_distinct_admin(env, monkeypatch):
    monkeypatch.setattr(prompts_api, "safety_critical", lambda agent, v, first=False: agent == "lost_card")
    gated(env)
    body = {"reason": "tighten refusal wording"}
    r = stepped(env, env.admin, f"{V2}/promote", body, ifm(env))
    assert r.status_code == 202 and r.json()["status"] == "awaiting_approval" and state(env, "v002") == "candidate"
    assert stepped(env, env.admin, f"{V2}/promote", body, ifm(env)).status_code == 202
    v2 = env.admin.get(f"{A}/lost_card").json()["versions"][0]
    assert v2["approval"]["needed"] and v2["approval"]["mine"] and len(v2["approval"]["requested_by"]) == 1
    env.app.state.ctx.users.add_user("bob", PW, "admin")
    bob = env.session("bob")
    r = stepped(env, bob, f"{V2}/promote", {"reason": "checked the diff"}, ifm(env))
    assert r.status_code == 200 and r.json()["status"] == "released" and state(env, "v002") == "active"
    assert len(env.admin.get(f"{A}/lost_card").json()["releases"][0]["approvals"]) == 2


def test_supervisor_releases_alone_with_a_step_up(env):
    gated(env)
    r = stepped(env, env.sup, f"{V2}/promote", {"reason": "feedback addressed"}, ifm(env))
    assert r.status_code == 200 and r.json()["status"] == "released" and state(env, "v002") == "active"


def test_rollback_retires_by_default_and_needs_step_up_only(env, monkeypatch):
    monkeypatch.setattr(prompts_api, "safety_critical", lambda agent, v, first=False: True)
    gated(env)
    from synapse.prompts.states import change_state
    change_state("lost_card", "v002", "active", "test", gate=gate_for(env.prompts), root=env.prompts)
    r = stepped(env, env.admin, f"{V2}/rollback", {"reason": "callers confused"}, ifm(env))
    assert r.status_code == 200 and r.json()["to_version"] == "v001", r.text
    assert (state(env, "v001"), state(env, "v002")) == ("active", "retired")
    assert env.admin.get(f"{A}/lost_card").json()["releases"][0]["action"] == "rollback"
    r = env.admin.post(f"{A}/lost_card/versions/v001/rollback", json={"reason": "again"}, headers={**env.admin.h, **ifm(env, "v001")})
    assert r.status_code == 409 and r.json()["error"]["code"] == "no_previous"


def test_read_only_registry_is_503_before_the_password(env):
    gated(env)
    (env.prompts / "registry.json").chmod(0o444)
    try:
        assert env.admin.get(A).json()["writable"] is False
        r = env.admin.post(f"{V2}/promote", json={"reason": "ready"}, headers={**env.admin.h, **ifm(env)})
        assert r.status_code == 503 and r.json()["error"]["code"] == "registry_read_only"
    finally:
        (env.prompts / "registry.json").chmod(0o644)


def test_feedback_is_masked_listed_and_closed_list(env):
    r = env.sup.post(f"{V2}/feedback", json={"code": "unclear_wording", "note": "said pin 1234\nfor card 4929 3847 5566 7788",
                                           "improve": True, "call_id": CALL}, headers=env.sup.h)
    assert r.status_code == 201 and "1234" not in r.text and "\n" not in r.json()["note"], r.text
    fb = env.sup.get(f"{A}/lost_card").json()["versions"][0]["feedback"]
    assert [(f["code"], f["improve"], f["author_role"], f["call_id"]) for f in fb] == [("unclear_wording", True, "supervisor", CALL)]
    assert env.sup.post(f"{V2}/feedback", json={"code": "free text here"}, headers=env.sup.h).status_code == 422
    assert env.sup.post(f"{A}/lost_card/versions/v009/feedback", json={"code": "tone"}, headers=env.sup.h).status_code == 404
    assert env.agent.post(f"{V2}/feedback", json={"code": "tone"}, headers=env.agent.h).status_code == 403


def test_diff_is_plain_lines(env):
    d = env.sup.get(f"{A}/lost_card/diff?from=v001&to=v002").json()
    assert {"op": "add", "text": "Keep it short."} in d["lines"] and not d["truncated"]
    assert env.sup.get(f"{A}/lost_card/diff?from=v001&to=../x").status_code == 422


def test_call_prompts_and_call_state_down(env):
    env.cs.usage = {"running": {}, "items": [{"agent": "lost_card", "version": "v001"}, {"agent": "<b>", "version": "v001"}]}
    assert env.sup.get(f"/api/calls/{CALL}/prompts").json() == {"items": [{"agent": "lost_card", "version": "v001"}], "status": "ok"}
    assert ("prompt_usage", CALL) in env.cs.requests
    env.cs.down = True
    assert env.sup.get(A).json()["evidence"] == "unavailable"


def test_safety_critical_rule(tmp_path, monkeypatch):
    base = dict(parent="v001", run="r", scores={}, token_count=None, state="candidate", state_changed_at="x", replaced=None, gate=None)

    def sc(agent, first=False, **kw):
        return prompts_api.safety_critical(agent, VersionEntry(**base, **kw), first=first)
    assert not sc("citation_guard") and not sc("lost_card", frozen_change="x") and not sc("guardrail", frozen_change="x")
    assert not any(sc(o) for o in ("sentiment", "guardrail", "quality", "supervisor")) and not sc("brand_new", first=True)
    table = tmp_path / "risk.json"
    monkeypatch.setattr(prompts_api, "RISK_TABLE_PATH", table)
    table.write_text(json.dumps({"observer": "R1", "guard_or_citation": "R0", "frozen_change": "R1", "new_agent": "R0"}))
    assert sc("sentiment") and not sc("citation_guard")
    table.write_text(json.dumps({"observer": "R0"}))
    assert not sc("sentiment") and sc("citation_guard") and sc("lost_card", frozen_change="x") and sc("n", first=True)
    table.write_text("{broken")
    assert sc("sentiment") and sc("citation_guard")
    table.unlink()
    assert sc("sentiment")
    assert json.dumps(prompts_api.CODES)


def test_an_active_version_promoted_by_the_gate_or_a_seed_says_so(env):
    reg = load_registry(env.prompts, "")
    want = {}
    for agent, e in reg.agents.items():
        active = next((k for k, v in e.versions.items() if v.state == "active"), None)
        t = next((t for t in reversed(e.transitions) if t.version == active and t.to_state == "active"), None)
        if t is not None and (t.reason.startswith("gate promote") or t.reason.startswith("seed")):
            want[agent] = (active, "gate" if t.reason.startswith("gate") else "seed")
    assert want, "the fixture registry has a gate or seed promotion"
    for agent, (version, how) in list(want.items())[:3]:
        v = next(x for x in env.sup.get(f"{A}/{agent}").json()["versions"] if x["version"] == version)
        assert v["changed_by"] == how
