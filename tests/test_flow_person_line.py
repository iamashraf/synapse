"""person_line (demo-2 A3 chat, K4 call): the escalate step reached by a handoff_human edge, behind ESCALATION_HUMANS."""
from types import SimpleNamespace

import pytest

from flow_registry_fixtures import v002_flows
from synapse.flow import lines, machine
from synapse.flow.loader import load_file
from synapse.flow.validate import validate
from synapse.workers.base import SynapseAgent  # noqa: F401  (import check: the worker side loads)
from seed_agents import FrontDoor
from tests.test_staff_escalation import World
from seeded import CATALOGUE
from scan_roots import DEPLOY, scan

PATH = "flows/person_line/v001.yaml"


def doc():
    return load_file(__import__("pathlib").Path(PATH))[0]


def test_loads_and_validates():
    assert validate(doc(), CATALOGUE).issues == ()


def test_handoff_human_reaches_the_escalate_step():
    d = doc()
    pos = machine.apply(d, machine.start(d, 0.0), "handoff_human", 1.0)
    assert d.steps[pos.step].type == "escalate"


def test_handoff_human_must_lead_to_an_escalate_step():
    from synapse.flow.loader import load_text
    text = open(PATH).read().replace("handoff_human: human", "handoff_human: bye")
    assert "handoff_human_target_wrong" in {i.code for i in validate(load_text(text, fmt="yaml"), CATALOGUE).issues}


def test_it_grants_no_bank_tool_and_no_verification():
    assert all(s.tools == [] for s in doc().steps.values() if s.type == "agent")


def test_every_flow_step_is_published_and_gated():
    from synapse.flow import store
    v = store.load_registry().flows["person_line"].versions["v001"]
    assert v.state == "active" and v.gate["ok"]


# ---- call-state: the flag gate ----

def flows_with_person_line(tmp_path):
    root = v002_flows(tmp_path)
    lines.bind("main", "person_line", "v001", number=None, label="Main line", exposure="public", approval=None,
               actor="t", channel="shell", root=root)
    return root


def new_call(w, channel="voice"):
    cid = w.c.post("/calls", json={"channel": channel}).json()["call_id"]
    return cid, {"Authorization": f"Bearer {w.app.state.calls[cid]['worker_token']}"}


def step_of(w, cid):
    return w.app.state.calls[cid]["flow"]["pos"]["step"]


def ask(w, cid, h):
    return w.c.post(f"/calls/{cid}/escalate", headers=h, json={"trigger": "caller_request", "reason": "asked_for_person"})


@pytest.mark.parametrize("channel", ["voice", "chat"])
def test_flag_on_asking_for_a_person_queues_it_and_reaches_the_escalate_step(tmp_path, monkeypatch, channel):
    w = World(tmp_path, monkeypatch, flows_root=flows_with_person_line(tmp_path))
    w.ready()
    cid, h = new_call(w, channel)
    assert step_of(w, cid) == "front"
    r = ask(w, cid, h)
    assert r.status_code == 200 and r.json()["state"] in ("queued", "offered"), r.text
    assert step_of(w, cid) == "human"
    assert w.app.state.escalation.store.open_escalation_of(cid) is not None
    acts = [(x.get("action"), x.get("outcome")) for x in w.rows() if x.get("id", x.get("call_id")) == cid]
    assert ("flow", "enter") in acts and any("escalat" in str(a) for a, _ in acts)


def test_the_line_playing_when_a_person_is_asked_for_is_kept_under_its_step_not_refused(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch, flows_root=flows_with_person_line(tmp_path))
    w.ready()
    cid, h = new_call(w)
    h = {**h, "X-Caller-Sid": "PA_first"}
    assert w.c.post(f"/calls/{cid}/caller_joined", json={"sid": "PA_first"}, headers=h).status_code == 200
    assert ask(w, cid, h).status_code == 200 and step_of(w, cid) == "human"
    spoken = lambda step: w.c.post(f"/calls/{cid}/flow/spoken", headers=h, json={"step": step, "interrupted": True, "chars": 9})  # noqa: E731
    assert spoken("front").status_code == 200 and step_of(w, cid) == "human"  # the worker still saw front when the line played
    assert w.app.state.calls[cid]["flow"]["trace"][-1]["step"] == "front"
    assert spoken("bye").status_code == 409  # a step the call was never on


def test_flag_off_there_is_no_escalation_and_the_flow_stays(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch, humans=False, flows_root=flows_with_person_line(tmp_path))
    cid, h = new_call(w)
    assert ask(w, cid, h).status_code in (404, 405)
    assert step_of(w, cid) == "front" and not hasattr(w.app.state, "escalation")


def test_nobody_free_leaves_the_caller_with_the_agent(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch, flows_root=flows_with_person_line(tmp_path))
    cid, h = new_call(w)  # nobody signed in: the caller is held for the window (R22), then unstaffed (R23)
    r = ask(w, cid, h)
    assert r.status_code == 200 and r.json()["mode"] == "waiting" and step_of(w, cid) == "human"
    eng = w.app.state.escalation
    w.t += eng.hold_s
    eng.tick()
    assert eng.store.open_escalation_of(cid) is None and eng.mode(cid) == "active"


# ---- worker: the fixed fallback line ----

def test_step_with_a_human_edge_has_the_request_human_tool_even_with_the_flag_off():
    step = doc().steps["front"]
    agent = FrontDoor(step=step, humans=False)
    ids = {t.id for t in agent._step_tools(step)}
    assert "request_human" in ids and "transfer" not in ids


def test_a_step_without_the_edge_has_no_human_tool():
    from synapse.flow.loader import load_file as lf
    d = lf(__import__("pathlib").Path("flows/lost_card_line/v002.yaml"))[0]
    assert "request_human" not in {t.id for t in FrontDoor(step=d.steps["front"])._step_tools(d.steps["front"])}


def test_flag_off_request_human_says_a_person_is_unavailable_and_offers_to_continue():
    import asyncio
    from livekit.agents import StopResponse
    from synapse.workers.escalation_lines import UNAVAILABLE, escalation_line
    from synapse.workers.human import make_request_human_tool
    said = []

    class Client:
        async def escalate(self, *a):
            raise RuntimeError("404")  # the route is absent with the flag off

    ag = SimpleNamespace(_claim=None, _claim_turn=lambda k: True)
    ctx = SimpleNamespace(userdata=SimpleNamespace(client=Client(), pump=None), session=SimpleNamespace(say=said.append, current_agent=ag))
    with pytest.raises(StopResponse):
        asyncio.run(make_request_human_tool()(ctx, reason="asked_for_person"))
    assert said == [UNAVAILABLE]
    assert "can't put you through" in said[0] and said[0].endswith("What do you need?") and not any(c.isdigit() for c in said[0])


# ---- A3: a chat call reaches the desk with its chat history ----

def post_line(w, cid, h, seq, who, text):
    assert w.c.post(f"/calls/{cid}/transcript", headers=h, json={"who": who, "text": text, "seq": seq}).status_code == 204


def chat_to_accept(tmp_path, monkeypatch, channel):
    w = World(tmp_path, monkeypatch, flows_root=flows_with_person_line(tmp_path))
    w.ready()
    cid, h = new_call(w, channel)
    if channel == "chat":  # a voice call's lines need the joined participant's sid; its desk view carries none anyway
        post_line(w, cid, h, 0, "caller", "I want a person about my card")
        post_line(w, cid, h, 1, "agent", "Let me get someone")
        post_line(w, cid, h, 2, "caller", "my number is 4111 1111 1111 1111")
    assert ask(w, cid, h).status_code == 200
    w.app.state.escalation.tick()
    offers = w.c.get("/staff/escalations/offers", headers=w.h()).json()["offers"]
    return w, cid, offers


def test_chat_origin_reaches_the_desk_with_the_chat_history(tmp_path, monkeypatch):
    w, cid, offers = chat_to_accept(tmp_path, monkeypatch, "chat")
    assert [o["kind"] for o in offers] == ["chat"]
    r = w.c.post(f"/staff/escalations/{offers[0]['eid']}/accept", headers=w.h())
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["kind"] == "chat"
    assert [(l["role"], l["seq"]) for l in body["history"]] == [("caller", 0), ("assistant", 1), ("caller", 2)]
    assert body["history"][0]["text"] == "I want a person about my card"
    assert "4111 1111 1111 1111" not in json_text(body)  # masked as the caller's own stream masks it


def json_text(x):
    import json
    return json.dumps(x)


def test_voice_origin_has_kind_voice_and_no_chat_history(tmp_path, monkeypatch):
    w, cid, offers = chat_to_accept(tmp_path, monkeypatch, "voice")
    assert [o["kind"] for o in offers] == ["voice"]
    body = w.c.post(f"/staff/escalations/{offers[0]['eid']}/accept", headers=w.h()).json()
    assert body["kind"] == "voice" and "history" not in body and body["token"]  # voice keeps its room token


# ---- wiring: the pump task made by agent.entrypoint has the done-callback attached ----

def test_entrypoint_attaches_on_pump_done_to_the_pump_task(monkeypatch):
    import asyncio
    from session_harness import fake_job_ctx
    from synapse.workers import agent

    monkeypatch.setenv("ESCALATION_HUMANS", "1")
    modes = []

    class DyingPump:
        def __init__(self, client, say, on_mode, **kw):
            self.on_mode = on_mode

        def consumed(self, seq):
            pass

        async def run(self):
            self.on_mode("waiting")
            raise RuntimeError("pump died")

    real = agent.on_pump_done
    monkeypatch.setattr(agent, "DirectivePump", DyingPump)
    monkeypatch.setattr(agent, "on_pump_done", lambda on_mode: real(lambda m: (modes.append(m), on_mode(m))))
    ctx = fake_job_ctx(monkeypatch)

    async def go():
        await agent.entrypoint(ctx)
        await asyncio.sleep(0.05)  # the dead pump's done-callback runs on the loop
    asyncio.run(go())
    assert modes == ["active"]  # the caller is handed back to the agent


@pytest.mark.parametrize("resume", [True, False])
def test_entrypoint_starts_the_pump_after_the_directives_call_state_says_were_taken(monkeypatch, resume):
    """I2 and M1: the cursor is set before the pump task runs, on a resumed worker and on a re-dispatched one without the flag."""
    import asyncio
    from session_harness import fake_job_ctx
    from synapse.workers import agent
    from synapse.workers.waiting import DirectivePump

    monkeypatch.setenv("ESCALATION_HUMANS", "1")
    started_after = []

    class Spy(DirectivePump):
        async def run(self):
            started_after.append((self.after, self.catch_up, self.person is not None))

    monkeypatch.setattr(agent, "DirectivePump", Spy)
    ctx = fake_job_ctx(monkeypatch, metadata={"call_id": "c1", "worker_token": "t", "resume": resume},
                       record={"active": "front_door", "directive_after": 7})

    async def go():
        await agent.entrypoint(ctx)
        await asyncio.sleep(0.05)
    asyncio.run(go())
    assert started_after == [(7, True, True)]  # the cursor and the backlog rule are set before the pump task runs


# ---- ESCALATION_HUMANS is on only in the demo overlay ----

def test_escalation_humans_is_set_only_by_the_demo_overlay():
    import pathlib, yaml
    root = pathlib.Path(__file__).resolve().parent.parent
    def flag(path):
        svcs = yaml.safe_load((root / path).read_text())["services"]
        return {n: str(s.get("environment", {}).get("ESCALATION_HUMANS")) for n, s in svcs.items() if "ESCALATION_HUMANS" in s.get("environment", {})}
    assert flag("deploy/compose.yaml") == {}
    assert flag("deploy/compose.demo.yaml") == {"callstate": "1", "agent": "1"}
    assert "ESCALATION_HUMANS" not in (root / "scripts/stack.sh").read_text()
    assert not any("ESCALATION_HUMANS" in p.read_text() for p in scan(DEPLOY, "*", 30, recursive=False) if p.is_file() and p.name != "compose.demo.yaml")


# ---- a chat-kind escalation: live at accept, hand-back, call end, wrap-up ----

def chat_accepted(tmp_path, monkeypatch):
    w, cid, offers = chat_to_accept(tmp_path, monkeypatch, "chat")
    eid = offers[0]["eid"]
    assert w.c.post(f"/staff/escalations/{eid}/accept", headers=w.h()).status_code == 200
    return w, cid, eid, w.app.state.escalation


def esc_rows(w, eid):
    return [r for r in w.rows() if r.get("resource") == f"esc:{eid}"]


def test_a_chat_person_is_live_at_accept_and_is_not_requeued_for_want_of_a_track(tmp_path, monkeypatch):
    w, cid, eid, eng = chat_accepted(tmp_path, monkeypatch)
    assert eng.store.get(eid).state == "live" and eng.mode(cid) == "passive"  # the person talks, the AI listens
    w.t += 60  # well past the connect window a voice call would have to meet
    eng.tick()
    assert eng.store.get(eid).state == "live" and eng.store.get(eid).owner == "agent-0001"


def test_chat_hand_back_returns_the_call_to_the_ai_and_wrap_up_saves(tmp_path, monkeypatch):
    w, cid, eid, eng = chat_accepted(tmp_path, monkeypatch)
    eng.hand_back(cid)
    e = eng.store.get(eid)
    assert e.state == "returned" and eng.mode(cid) == "active"
    assert eng.store.presence("agent-0001").state == "wrap_up"
    assert step_of(w, cid) == "human"  # the flow has no edge back: the position stays (the AI agent carries on)
    assert w.c.post("/staff/wrapup", json={"disposition": "resolved"}, headers=w.h()).status_code == 200
    assert eng.store.get(eid).outcome == "resolved" and eng.store.presence("agent-0001").state == "ready"
    assert "escalation wrap-up saved" in {r["reason"] for r in esc_rows(w, eid)}


def test_chat_call_end_while_a_person_is_active_ends_the_escalation_and_wraps_up(tmp_path, monkeypatch):
    w, cid, eid, eng = chat_accepted(tmp_path, monkeypatch)
    keypad = w.app.state.calls[cid]["keypad_token"]
    assert w.c.post(f"/calls/{cid}/end", headers={"X-Keypad-Token": keypad}).status_code == 200
    e = eng.store.get(eid)
    assert e.state == "closed" and e.outcome == "call_ended" and eng.store.presence("agent-0001").state == "wrap_up"
    assert w.c.post("/staff/wrapup", json={"disposition": "resolved"}, headers=w.h()).status_code == 200


def test_chat_call_end_while_waiting_closes_the_queued_escalation(tmp_path, monkeypatch):
    w, cid, offers = chat_to_accept(tmp_path, monkeypatch, "chat")
    eid = offers[0]["eid"]
    keypad = w.app.state.calls[cid]["keypad_token"]
    assert w.c.post(f"/calls/{cid}/end", headers={"X-Keypad-Token": keypad}).status_code == 200
    eng = w.app.state.escalation
    assert (eng.store.get(eid).state, eng.store.get(eid).outcome) == ("closed", "call_ended")
    assert eng.store.open_escalation_of(cid) is None and eng.store.presence("agent-0001").state == "ready"


# ---- the desk's chat history: read-time mask, size cap, no voice token on chat ----

def test_history_masks_a_raw_stored_line(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch, flows_root=flows_with_person_line(tmp_path))
    w.ready()
    cid, h = new_call(w, "chat")
    w.app.state.calls[cid]["transcript"] = [  # stored raw, past the write-time mask
        {"seq": 0, "at": "2025-01-01T00:00:00Z", "who": "caller", "text": "my card is 4111 1111 1111 1111 and pin 4821", "final": True}]
    assert ask(w, cid, h).status_code == 200
    w.app.state.escalation.tick()
    eid = w.c.get("/staff/escalations/offers", headers=w.h()).json()["offers"][0]["eid"]
    body = w.c.post(f"/staff/escalations/{eid}/accept", headers=w.h()).json()
    text = body["history"][0]["text"]
    assert "4111" not in text and "4821" not in text and "withheld" in text


def test_history_is_capped_oldest_first_with_the_dropped_count(tmp_path, monkeypatch):
    from synapse.callstate import staff_escalation as se
    w = World(tmp_path, monkeypatch, flows_root=flows_with_person_line(tmp_path))
    w.ready()
    cid, h = new_call(w, "chat")
    n = se.HISTORY_LINES + 7
    w.app.state.calls[cid]["transcript"] = [
        {"seq": i, "at": "2025-01-01T00:00:00Z", "who": "caller", "text": "hello " + "x" * 3000 if i == n - 1 else "hello", "final": True}
        for i in range(n)]
    assert ask(w, cid, h).status_code == 200
    w.app.state.escalation.tick()
    eid = w.c.get("/staff/escalations/offers", headers=w.h()).json()["offers"][0]["eid"]
    body = w.c.post(f"/staff/escalations/{eid}/accept", headers=w.h()).json()
    assert len(body["history"]) == se.HISTORY_LINES and body["history_dropped"] == 7
    assert body["history"][0]["seq"] == 7 and body["history"][-1]["seq"] == n - 1  # the oldest were dropped
    assert len(body["history"][-1]["text"]) == se.HISTORY_CHARS


def test_chat_accept_returns_no_token(tmp_path, monkeypatch):
    w, cid, offers = chat_to_accept(tmp_path, monkeypatch, "chat")
    chat = w.c.post(f"/staff/escalations/{offers[0]['eid']}/accept", headers=w.h()).json()
    assert chat["token"] is None


# ---- the person line is its own bound line (B1: each case its own flow) ----

def test_the_person_line_is_bound_public_with_its_own_flow_id():
    from synapse.flow import lines, store
    rows = {r["id"]: r for r in lines.list_lines()}
    p = rows["person"]
    assert (p["flow"], p["version"], p["exposure"], p["number"]) == ("person_line", "v001", "public", "+15550100002")
    assert p["flow"] != rows["main"]["flow"]  # not inside main_line
    assert [r["id"] for r in rows.values() if r["flow"] == "person_line"] == ["person"]  # no other line runs the person flow (ten-lines-r: balance, dispute, replace_card, general have their own flows)
    r = lines.resolve_line("person")  # validated again at resolve: the escalate step passes the validator
    assert r.flow == "person_line" and validate(r.doc, CATALOGUE).ok
    assert store.load_registry().flows["person_line"].versions["v001"].gate["ok"]


# ---- a non-person flow: request_human reaches the desk (it is on every flow step when the flag is on) ----

@pytest.mark.parametrize("channel", ["voice", "chat"])
def test_request_human_from_lost_card_line_reaches_the_desk(tmp_path, monkeypatch, channel):
    w = World(tmp_path, monkeypatch, flows_root=v002_flows(tmp_path))  # main = lost_card_line v002: no handoff_human edge
    w.ready()
    cid, h = new_call(w, channel)
    assert w.app.state.calls[cid]["flow"]["name"] == "lost_card_line"
    assert ask(w, cid, h).status_code == 200
    w.app.state.escalation.tick()
    offers = w.c.get("/staff/escalations/offers", headers=w.h()).json()["offers"]
    assert [(o["call_id"], o["kind"]) for o in offers] == [(cid, channel)]
    assert step_of(w, cid) == "front"  # no edge: the position stays, the escalation stands


def test_every_flow_agent_step_gets_request_human_when_the_flag_is_on():
    from session_harness import LostCard
    d = load_file(__import__("pathlib").Path("flows/lost_card_line/v002.yaml"))[0]
    for cls, sid in ((FrontDoor, "front"), (LostCard, "lost_card")):
        assert "request_human" in {t.id for t in cls(step=d.steps[sid], humans=True)._step_tools(d.steps[sid])}


def test_four_case_lines_are_bound_each_to_its_own_flow():  # account_line does not exist yet
    from synapse.flow import lines
    rows = {r["id"]: r for r in lines.list_lines()}
    assert {k: rows[k]["flow"] for k in ("lost_card", "product", "person", "chat_to_call")} == {
        "lost_card": "lost_card_line", "product": "product_line", "person": "person_line", "chat_to_call": "chat_to_call_line"}
    for k in rows:
        assert lines.resolve_line(k).flow == rows[k]["flow"]


# ---- every public line stays inside main's tools ----

def runtime_tools(doc):
    """The tool ids each agent step's agent really holds (step list + transfer / request_human as workers/base.py adds
    them, humans on), the way the worker builds the agent. step_refused is the always-present stub."""
    from synapse.studio.load_agent import load_agent
    out = set()
    for step in doc.steps.values():
        if step.type == "agent":
            out |= {t.id for t in load_agent(step.agent)(step=step, humans=True)._step_tools(step)}
    return out - {"step_refused"}


def public_line_tools():
    from synapse.flow import lines
    got = {}
    for row in lines.list_lines():
        if row["exposure"] == "public":
            got[row["id"]] = runtime_tools(lines.resolve_line(row["id"]).doc)
    return got


def outside_main(got):
    return {line: tools - got["main"] for line, tools in got.items() if not tools <= got["main"]}


def test_every_public_line_uses_only_tools_main_has():
    # main's own set (main_line v003, the union over all its agent steps) is the ceiling: main is what a caller reaches today
    got = public_line_tools()
    assert set(got) >= {"main", "lost_card", "product", "person", "chat_to_call"}
    assert outside_main(got) == {}


def test_a_public_line_with_a_tool_main_lacks_is_caught(monkeypatch):
    from synapse.flow import lines
    real = lines.resolve_line
    main_row = next(r for r in lines.list_lines() if r["id"] == "main")
    on_main = {r["id"] for r in lines.list_lines() if (r["flow"], r["version"]) == (main_row["flow"], main_row["version"])}
    assert "main" in on_main

    def main_without_recall_memory(line_id, **kw):
        r = real(line_id, **kw)
        if line_id in on_main:
            r.doc.steps["lost_card"].tools.remove("recall_memory")
        return r
    monkeypatch.setattr(lines, "resolve_line", main_without_recall_memory)
    assert outside_main(public_line_tools()) == {"lost_card": {"recall_memory"}}


def test_history_masks_before_it_cuts_so_a_pan_over_the_cut_does_not_leak(tmp_path, monkeypatch):
    from synapse.callstate import staff_escalation as se
    w = World(tmp_path, monkeypatch, flows_root=flows_with_person_line(tmp_path))
    w.ready()
    cid, h = new_call(w, "chat")
    text = "ok " * 332 + " 4111111111111111 thanks"  # the PAN starts at char 997: cut first, 3 digits ("411") would be left and not masked
    assert text.index("4111") == 997 and se.HISTORY_CHARS == 1000
    w.app.state.calls[cid]["transcript"] = [{"seq": 0, "at": "2025-01-01T00:00:00Z", "who": "caller", "text": text, "final": True}]
    assert ask(w, cid, h).status_code == 200
    w.app.state.escalation.tick()
    eid = w.c.get("/staff/escalations/offers", headers=w.h()).json()["offers"][0]["eid"]
    shown = w.c.post(f"/staff/escalations/{eid}/accept", headers=w.h()).json()["history"][0]["text"]
    assert not any(c.isdigit() for c in shown), shown[-30:]
