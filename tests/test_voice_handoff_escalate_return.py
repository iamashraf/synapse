"""Gap 6: the flow does not stay on the terminal escalate step once the escalation is over (cancel, queue timeout, hand-back)."""
from tests.test_flow_person_line import ask, flows_with_person_line, new_call, step_of
from tests.test_staff_escalation import World


def world(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch, flows_root=flows_with_person_line(tmp_path))
    w.ready()
    cid, h = new_call(w)
    h["X-Caller-Sid"] = "PA_first"
    assert w.c.post(f"/calls/{cid}/caller_joined", json={"sid": "PA_first"}, headers=h).status_code == 200
    assert ask(w, cid, h).status_code == 200 and step_of(w, cid) == "human"
    return w, cid, h


def position(w, cid, h) -> str:
    return w.c.get(f"/calls/{cid}/flow", headers=h).json()["step"]


def test_the_position_stays_on_the_escalate_step_while_the_caller_waits(tmp_path, monkeypatch):
    w, cid, h = world(tmp_path, monkeypatch)
    assert position(w, cid, h) == "human"


def test_cancel_returns_the_position_to_the_agent_step(tmp_path, monkeypatch):
    w, cid, h = world(tmp_path, monkeypatch)
    assert w.c.post(f"/calls/{cid}/escalation/cancel", headers=h, json={}).status_code == 200
    assert position(w, cid, h) == "front"


def test_queue_timeout_returns_the_position_to_the_agent_step(tmp_path, monkeypatch):
    w, cid, h = world(tmp_path, monkeypatch)
    w.t += 100_000
    w.app.state.escalation.tick()
    assert w.app.state.escalation.mode(cid) == "active"
    assert position(w, cid, h) == "front"


def test_hand_back_returns_the_position_to_the_agent_step_and_not_before(tmp_path, monkeypatch):
    w, cid, h = world(tmp_path, monkeypatch)
    eng = w.app.state.escalation
    eng.tick()
    eid = eng.store.open_escalation_of(cid).eid
    assert w.c.post(f"/staff/escalations/{eid}/accept", headers=w.h()).status_code == 200
    eng.track_seen(cid)
    assert position(w, cid, h) == "human"  # a person has the call: still on the escalate step
    eng.hand_back(cid)
    assert position(w, cid, h) == "front"


def test_after_the_queue_timeout_the_worker_can_end_the_call_through_the_flow(tmp_path, monkeypatch):
    w, cid, h = world(tmp_path, monkeypatch)
    w.t += 100_000
    w.app.state.escalation.tick()
    pos = w.c.get(f"/calls/{cid}/flow", headers=h).json()
    r = w.c.post(f"/calls/{cid}/flow/event", headers=h, json={"event": "max_turns", "from_step": pos["step"], "seq": pos["seq"]})
    assert r.status_code == 200 and r.json()["step"] == "bye"


def seq_of(w, cid, h) -> int:
    return w.c.get(f"/calls/{cid}/flow", headers=h).json()["seq"]


def test_the_sequence_only_goes_forward_across_a_cancel_and_a_stale_event_is_refused(tmp_path, monkeypatch):
    w, cid, h = world(tmp_path, monkeypatch)
    waiting = w.c.get(f"/calls/{cid}/flow", headers=h).json()
    assert w.c.post(f"/calls/{cid}/escalation/cancel", headers=h, json={}).status_code == 200
    back = w.c.get(f"/calls/{cid}/flow", headers=h).json()
    assert back["step"] == "front" and back["seq"] > waiting["seq"]
    stale = {"event": "max_turns", "from_step": "front", "seq": waiting["seq"] - 1}  # the position before the escalation
    assert w.c.post(f"/calls/{cid}/flow/event", headers=h, json=stale).status_code == 409
    again = ask(w, cid, h)  # a second cycle keeps counting up
    assert again.status_code == 200 and seq_of(w, cid, h) > back["seq"]


def test_a_worker_engine_that_saw_the_escalate_step_returns_to_the_agent_step(tmp_path, monkeypatch):
    import asyncio
    import httpx
    from synapse.workers.common import CallStateClient
    from synapse.workers.flow_direct import DirectEngine
    w, cid, h = world(tmp_path, monkeypatch)
    client = CallStateClient(cid, h["Authorization"].split()[1], agent="front_door", base_url="http://127.0.0.1:8800",
                             transport=httpx.ASGITransport(app=w.app))
    client.caller_sid = "PA_first"

    async def go():
        e = DirectEngine(client, session=None)
        e._graph = (await client.get_flow_graph())["graph"]
        e.view = e._view(await client.get_flow())  # the worker saw `human`
        assert e.view.step == "human"

        async def noop(view):
            pass
        e._enter = noop
        w.c.post(f"/calls/{cid}/escalation/cancel", headers=h, json={})
        await e.observed(await client.get_flow())
        return e.view
    v = asyncio.run(go())
    assert v.step == "front"


def test_the_saved_position_survives_the_store_round_trip(tmp_path, monkeypatch):
    import json
    w, cid, h = world(tmp_path, monkeypatch)
    part = json.loads(json.dumps(w.app.state.calls[cid]["flow"]))  # what the store keeps and reloads
    assert part["resume"]["step"] == "front"
