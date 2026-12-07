"""Step d: a flow names a studio agent; the studio locks it on publish, call-state pins its record on the call,
the policy allows only its grants, the worker rebuilds it only from the pinned record (approved tools only), and the
kill switch or a disable stops it at the next request."""
import copy

import pytest

from flow_fixtures import example_data
from synapse.callmemory import CallMemory
from synapse.callstate import flowstate
from synapse.policy import calls
from synapse.policy.agent_view import BUILTIN, AgentView
from synapse.studio.api import staff
from test_studio_agent import body
from test_studio_wiring import LINE, Wired, binding, pinned, start

AGENT = "card_helper"


def agent_body(**kw):
    return body(name=AGENT, guardrail=None, policies=[], knowledge_tags=[], routing=None, **kw)


def studio_flow():
    d = example_data()
    d["steps"] = {
        "front": {**d["steps"]["front"], "on": {"handoff_card_helper": "helper", "timeout": "bye", "max_turns": "bye"}},
        "helper": {"type": "agent", "agent": AGENT, "tools": ["list_cards", "request_freeze"],
                   "max_turns": 200, "timeout_s": 1800,
                   "on": {"handoff_front_door": "front", "confirm_request_freeze": "freeze_confirm", "timeout": "bye", "max_turns": "bye"}},
        "freeze_confirm": {"type": "confirm", "action": "request_freeze", "timeout_s": 120,
                           "on": {k: "helper" for k in ("yes", "no", "unclear", "failed", "timeout")}},
        "bye": {"type": "end"}}
    return d


class AgentWired(Wired):
    def live(self, kind, name, body):
        if kind == "agent":  # promote to live needs the promoter to have read the agent's impact list
            orig = self.env.promote

            def promote(v, env, kind="guardrail", name="g_one", **kw):
                if env == "live":
                    assert self.env.call("GET", f"/internal/studio/v1/blocks/agent/{name}/impact?version={v}").status_code == 200
                return orig(v, env, kind, name, **kw)
            self.env.promote = promote
            try:
                return super().live(kind, name, body)
            finally:
                self.env.promote = orig
        return super().live(kind, name, body)

    def setup(self):
        self.live("agent", AGENT, agent_body())
        from synapse.studio import bundle
        self.env.s.activeset = lambda: bundle.store_activeset(self.env.store)  # as build_service wires it
        self.live_flow(studio_flow())
        self.live_binding()


@pytest.fixture
def w(tmp_path, monkeypatch):
    monkeypatch.setattr(staff, "TEST_ENABLED", True)
    monkeypatch.setenv("CALL_ALLOW_TEST_LINES", "1")
    wired = AgentWired(tmp_path)
    wired.setup()
    yield wired
    wired.env.store.close()


def test_publish_locks_the_studio_agent_and_its_tools(w):
    v = w.env.store.active_version("flow", "demo_flow")
    assert set(v.locks) == {f"agent:{AGENT}", "tool:list_cards", "tool:request_freeze"}


def test_the_call_pins_the_agent_record_and_the_view_carries_it(w):
    c = w.callstate()
    r = start(c, line=LINE, test=True)
    f = pinned(w, r)
    rec = f["studio"]["agents"][AGENT]
    assert rec["version"] == "v001" and set(rec["tools"]) == {"list_cards", "request_freeze"}
    assert set(rec["action_tiers"]) == {"list_cards", "request_freeze", "confirm_freeze", "freeze_card"}
    assert flowstate.view(f, 0.0)["studio_agents"][AGENT]["system_sha256"] == rec["system_sha256"]


def test_pin_holds_when_the_agent_is_promoted_again(w):
    c = w.callstate()
    r = start(c, line=LINE, test=True)
    w.live("agent", AGENT, agent_body(title="Card helper two"))
    w.tick()
    # the flow still locks v001, which is no longer active: new calls are refused until the flow is published again
    assert start(c, line=LINE, test=True).status_code == 503
    assert w.snap.adopted()["dropped"][f"binding/{LINE}"] == "agent_unpinned"  # never silent: said with the other drops
    first = pinned(w, r)["studio"]["agents"][AGENT]
    assert first["version"] == "v001" and first["definition"]["title"] == "Card replacement"  # the running call is untouched
    w.live_flow(studio_flow() | {"description": "relocked"})
    w.live_binding(binding(version="v002"))
    w.tick()
    assert pinned(w, start(c, line=LINE, test=True))["studio"]["agents"][AGENT]["version"] == "v002"


def test_policy_allows_only_the_grants_of_the_pinned_agent(w):
    c = w.callstate()
    f = pinned(w, start(c, line=LINE, test=True))
    view = AgentView(f["studio"]["agents"])
    rec = CallMemory(active=AGENT, tier="strong_verified")
    assert calls.action_refusal(rec, "list_cards", view) is None
    assert calls.action_refusal(rec, "get_balance", view) == f"not allowed for {AGENT}"  # not granted: default deny
    assert calls.action_refusal(CallMemory(active=AGENT, tier="unverified"), "request_freeze", view) == "tier too low"
    assert calls.action_refusal(rec, "list_cards", BUILTIN) == f"not allowed for {AGENT}"  # unpinned: no such agent
    assert calls.handoff_refusal({"state": "verified"}, CallMemory(active="front_door", tier="strong_verified"), AGENT, 6, view) is None
    assert calls.handoff_refusal({"state": "verified"}, CallMemory(active="front_door", tier="strong_verified"), AGENT, 6) == "unknown target"


def test_kill_switch_stops_the_pinned_agent_at_the_next_request(w):
    c = w.callstate()
    f = pinned(w, start(c, line=LINE, test=True))
    agents = f["studio"]["agents"]
    assert w.snap.disabled_agents(agents) == frozenset()
    assert w.env.call("PUT", "/internal/studio/v1/kill-switch", json={"on": True, "reason_code": "incident"}).status_code == 200
    w.tick()
    w.snap.check_reload()
    off = w.snap.disabled_agents(agents)
    assert off == {AGENT}
    assert calls.action_refusal(CallMemory(active=AGENT, tier="strong_verified"), "list_cards", AgentView(agents, off)) == "agent disabled"


def test_disabled_agent_version_stops_it_and_its_line(w):
    c = w.callstate()
    agents = pinned(w, start(c, line=LINE, test=True))["studio"]["agents"]
    sha = w.env.sha("v001", "agent", AGENT)
    r = w.env.call("POST", w.env.vpath("v001", "agent", AGENT) + "/disable", json={"reason_code": "incident"},
                   headers={"if-match": f'"{sha}"'})
    assert r.status_code == 200, r.text
    w.tick()
    assert start(c, line=LINE, test=True).status_code == 503  # new calls: the line is unavailable
    assert w.snap.disabled_agents(agents) == {AGENT}  # the running call: its agent stops at the next request


# -- the worker side

@pytest.fixture
def record(w):
    c = w.callstate()
    return pinned(w, start(c, line=LINE, test=True))["studio"]["agents"][AGENT]


def test_worker_builds_the_agent_from_the_pinned_record_with_approved_tools_only(record):
    from synapse.workers import studio_agent as sa
    cls = sa.build(AGENT, record)
    assert cls.label == AGENT and cls.studio_tools == {"list_cards", "request_freeze"}
    assert "## Role" in cls.studio_text


@pytest.mark.parametrize("tamper,code", [
    (lambda r: r["definition"]["prompt"].update(role="You help a caller with any bank card."), "hash_mismatch"),
    (lambda r: r.update(catalogue_sha256="0" * 64), "stale_image"),
    (lambda r: r["definition"].update(grants=["list_cards"]), "body_invalid"),
    (lambda r: r["tools"]["list_cards"].update(impl="search_knowledge"), "factory_missing"),
    (lambda r: r["definition"].update(name="other"), "body_invalid"),
])
def test_worker_refuses_a_tampered_record(record, tamper, code):
    from synapse.workers import studio_agent as sa
    bad = copy.deepcopy(record)
    tamper(bad)
    with pytest.raises(sa.StudioRefused) as e:
        sa.build(AGENT, bad)
    assert e.value.code == code


def test_resolve_finds_only_registered_verified_agents(record):
    from synapse.workers import studio_agent as sa
    from synapse.workers.base import resolve
    sa._built.clear()
    with pytest.raises(KeyError):
        resolve(AGENT)
    bad = copy.deepcopy(record)
    bad["system_sha256"] = "0" * 64
    sa.register({AGENT: bad})
    with pytest.raises(sa.StudioRefused):
        resolve(AGENT)
    sa._built.clear()
    sa.register({AGENT: record})
    assert resolve(AGENT).label == AGENT
    sa._built.clear()


# -- over call-state's HTTP routes: the front door hands the caller to the studio agent

def worker_headers(call, sid="PA_first"):
    return {"Authorization": f"Bearer {call['worker_token']}", "X-Caller-Sid": sid}


def test_handoff_to_the_studio_agent_then_only_its_grants_then_kill(w):
    c = w.callstate()
    call = start(c, line=LINE, test=True).json()
    cid = call["call_id"]
    call["worker_token"] = w.app.state.calls[cid]["worker_token"]
    h = worker_headers(call)
    assert c.post(f"/calls/{cid}/caller_joined", json={"sid": "PA_first"}, headers=h).status_code == 200
    assert c.post(f"/calls/{cid}/verify", json={"customer_id": "C1001", "pin": "4821", "card_last4": "1111"},
                  headers={"X-Keypad-Token": call["keypad_token"]}).status_code == 200
    assert c.post(f"/calls/{cid}/handoff?flow=true", json={"to": AGENT}, headers=h).status_code == 200
    r = c.post(f"/calls/{cid}/joined?flow=true", json={"agent": AGENT}, headers=h)
    assert r.status_code == 200, r.text
    assert r.json()["flow"]["studio_agents"][AGENT]["version"] == "v001"
    assert c.post(f"/calls/{cid}/action/list_cards?flow=true", json={"card": "card-1"}, headers=h).status_code == 200
    assert c.post(f"/calls/{cid}/action/get_balance", json={"card": "card-1"}, headers=h).status_code == 403  # not granted
    assert w.env.call("PUT", "/internal/studio/v1/kill-switch", json={"on": True, "reason_code": "incident"}).status_code == 200
    w.tick()
    r = c.post(f"/calls/{cid}/action/list_cards?flow=true", json={"card": "card-1"}, headers=h)
    assert r.status_code == 403  # the next request after the kill
    import json
    rows = [json.loads(x) for x in (w.tmp / "audit.jsonl").read_text().splitlines()]
    assert any(x.get("reason") == "agent disabled" for x in rows)


def test_studio_agent_instance_holds_only_its_grants(record):
    from synapse.workers import studio_agent as sa
    agent = sa.build(AGENT, record)()
    ids = {t.id for t in agent.tools}
    assert {"list_cards", "request_freeze"} <= ids
    assert not ids & {"check_balance", "list_transactions", "order_replacement_card", "recall_memory"}
    assert agent.instructions.startswith(sa.build(AGENT, record).studio_text[:40])


def test_front_door_step_lists_the_studio_team_only_when_it_is_pinned_and_verified(record):
    from synapse.flow.loader import load_text
    import json
    from synapse.workers import studio_agent as sa
    from synapse.workers.base import studio_teams
    front = load_text(json.dumps(studio_flow()), fmt="json").steps["front"]
    sa._built.clear()
    assert studio_teams(front) == ""
    sa.register({AGENT: record})
    assert f"call transfer with {AGENT}" in studio_teams(front)
    sa._built.clear()


# -- open_dispute is a catalogue Impl: a studio agent can grant it and a studio flow can confirm it

def dispute_flow():
    d = studio_flow()
    d["steps"]["helper"] = {**d["steps"]["helper"], "tools": ["list_transactions", "open_dispute"],
                            "on": {"handoff_front_door": "front", "confirm_open_dispute": "dispute_confirm", "timeout": "bye", "max_turns": "bye"}}
    del d["steps"]["freeze_confirm"]
    d["steps"]["dispute_confirm"] = {"type": "confirm", "action": "open_dispute", "timeout_s": 120,
                                     "on": {k: "helper" for k in ("yes", "no", "unclear", "failed", "timeout")}}
    return d


def test_a_studio_agent_grants_open_dispute_and_a_flow_confirms_it_through_to_the_worker(tmp_path, monkeypatch):
    monkeypatch.setattr(staff, "TEST_ENABLED", True)
    monkeypatch.setenv("CALL_ALLOW_TEST_LINES", "1")
    w = AgentWired(tmp_path)
    try:
        w.live("agent", AGENT, agent_body(grants=["list_transactions", "open_dispute"], prompt={
            "role": "You help a caller dispute a charge.", "style": "Calm and brief.", "tool_notes": {}}))
        from synapse.studio import bundle
        w.env.s.activeset = lambda: bundle.store_activeset(w.env.store)
        w.live_flow(dispute_flow())
        w.live_binding()
        assert set(w.env.store.active_version("flow", "demo_flow").locks) == {f"agent:{AGENT}", "tool:list_transactions", "tool:open_dispute"}
        rec = pinned(w, start(w.callstate(), line=LINE, test=True))["studio"]["agents"][AGENT]
        assert set(rec["action_tiers"]) == {"list_transactions", "request_dispute", "confirm_dispute", "open_dispute"}
        view, mem = AgentView({AGENT: rec}), CallMemory(active=AGENT, tier="strong_verified")
        assert calls.action_refusal(mem, "request_dispute", view) is None
        assert calls.action_refusal(mem, "request_freeze", view) == f"not allowed for {AGENT}"
        from synapse.workers import studio_agent as sa
        assert sa.build(AGENT, rec).studio_tools == {"list_transactions", "open_dispute"}
    finally:
        w.env.store.close()
