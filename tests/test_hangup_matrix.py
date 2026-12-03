"""How a call ends (the hang-up matrix, ~/notes/synapse/specs/2026-12-03-hangup-matrix.md): every end the
assistant makes plays its line in full and really ends the call and its room; each call gets one end reason from
store.END_REASONS, written once; a person on the call keeps it. SYNAPSE_CLOSING_FEEDBACK is off here: these paths
must work without it."""
import asyncio
import json
import time
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from session_harness import fake_job_ctx, harness, run_shutdown
from test_callstate_staff_wiring import ORIGIN, Clock
from test_idle_caller import idle, said, watched
from test_worker_flow_engine import engine, tick

from livekit.agents import CloseReason
from synapse.callstate.app import create_app
from synapse.callstate.store import END_REASONS, WORKER_END_REASONS
from synapse.workers import agent, lines
from synapse.workers.closing import end
from synapse.workers.human import StaffOnCall, end_call_no_colleague


@pytest.fixture(autouse=True)
def flag_off(monkeypatch):
    monkeypatch.delenv("SYNAPSE_CLOSING_FEEDBACK", raising=False)


# --- call-state: one reason per call, the room goes with the call

class Rooms:
    def __init__(self):
        self.deleted = []

    def dispatch(self, agent_name, room, metadata):
        pass

    def delete_room(self, room):
        self.deleted.append(room)

    def remove_participant(self, room, identity):
        pass


@pytest.fixture
def cs(tmp_path):
    rooms = Rooms()
    app = create_app(dispatcher=rooms, audit_path=str(tmp_path / "audit.jsonl"), clock=Clock())
    c = TestClient(app, base_url=ORIGIN, headers={"Origin": ORIGIN})
    call = c.post("/calls").json()
    call["worker_token"] = app.state.calls[call["call_id"]]["worker_token"]
    assert c.post(f"/calls/{call['call_id']}/caller_joined", json={"sid": "PA_first"}, headers=wk(call)).status_code == 200
    return app, c, call, rooms, tmp_path / "audit.jsonl"


def wk(call):
    return {"Authorization": f"Bearer {call['worker_token']}", "X-Caller-Sid": "PA_first"}


def end_rows(path, cid):
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    return [r for r in rows if r.get("call_id") == cid and r.get("action") in ("end", "closed", "intervention", "expired", "idle")]


def wait_deleted(rooms, n=1):
    for _ in range(100):  # finish deletes the room on a thread
        if len(rooms.deleted) >= n:
            return rooms.deleted
        time.sleep(0.01)
    return rooms.deleted


@pytest.mark.parametrize("reason", sorted(WORKER_END_REASONS))
def test_the_workers_closed_report_records_its_reason_once_in_the_call_and_the_audit(cs, reason):
    app, c, call, _, audit = cs
    cid = call["call_id"]
    assert c.post(f"/calls/{cid}/closed", json={"reason": reason}, headers=wk(call)).status_code == 200
    assert app.state.calls[cid]["ended_reason"] == reason
    assert [r["reason"] for r in end_rows(audit, cid)] == [reason]


def test_an_older_worker_with_no_body_still_closes_as_closed(cs):
    app, c, call, _, _ = cs
    assert c.post(f"/calls/{call['call_id']}/closed", headers=wk(call)).status_code == 200
    assert app.state.calls[call["call_id"]]["ended_reason"] == "closed"


@pytest.mark.parametrize("claimed", ["hangup", "observer_end", "expired", "made_up", "x" * 40])
def test_a_worker_cannot_claim_anothers_end(cs, claimed):
    app, c, call, _, _ = cs
    assert c.post(f"/calls/{call['call_id']}/closed", json={"reason": claimed}, headers=wk(call)).status_code == 422
    assert app.state.calls[call["call_id"]]["state"] != "ended"


def test_the_first_end_stands_a_later_hang_up_changes_nothing(cs):
    app, c, call, _, audit = cs
    cid = call["call_id"]
    assert c.post(f"/calls/{cid}/closed", json={"reason": "goodbye"}, headers=wk(call)).status_code == 200
    at = app.state.calls[cid]["ended_at"]
    assert c.post(f"/calls/{cid}/end", headers={"X-Keypad-Token": call["keypad_token"]}).status_code == 200
    got = app.state.calls[cid]
    assert got["ended_reason"] == "goodbye" and got["ended_at"] == at and len(end_rows(audit, cid)) == 1


@pytest.mark.parametrize("how", ["closed", "keypad", "observer", "no agent"])
def test_every_end_deletes_the_voice_room(cs, how):
    app, c, call, rooms, _ = cs
    cid = call["call_id"]
    if how == "closed":
        c.post(f"/calls/{cid}/closed", json={"reason": "lapse"}, headers=wk(call))
    elif how == "keypad":
        c.post(f"/calls/{cid}/end", headers={"X-Keypad-Token": call["keypad_token"]})
    elif how == "observer":
        from test_callstate_staff_wiring import peer_client
        assert peer_client(app, "observer").post(f"/calls/{cid}/interventions", json={"kind": "end", "turn": 1}).status_code == 204
    else:
        app.state.watcher.end_call(cid, "no agent")
    assert app.state.calls[cid]["state"] == "ended"
    assert wait_deleted(rooms) == [app.state.calls[cid]["room"]]


@pytest.mark.parametrize("detail, reason", [("caller left", "caller_left"), ("no agent", "expired")])
def test_the_watchers_end_names_who(cs, detail, reason):
    app, _, call, _, _ = cs
    app.state.watcher.end_call(call["call_id"], detail)
    assert app.state.calls[call["call_id"]]["ended_reason"] == reason


def test_the_observers_end_is_its_own_reason(cs):
    app, _, call, _, _ = cs
    from test_callstate_staff_wiring import peer_client
    peer_client(app, "observer").post(f"/calls/{call['call_id']}/interventions", json={"kind": "end", "turn": 1})
    assert app.state.calls[call["call_id"]]["ended_reason"] == "observer_end"


def test_a_hang_up_with_a_freeze_waiting_for_its_yes_runs_nothing_after(tmp_path):
    from test_callstate import act, confirm, mk, page, to_specialist, verify
    app = create_app(dispatcher=Rooms(), audit_path=str(tmp_path / "audit.jsonl"), dispatch_sleep=lambda s: None)
    c = page(app)
    call = mk(c)
    verify(c, call)
    to_specialist(c, call)
    confirm(c, call, "card-1")  # asked and said yes: only the act is left
    assert c.post(f"/calls/{call['call_id']}/end", headers={"X-Keypad-Token": call["keypad_token"]}).status_code == 200
    assert app.state.calls[call["call_id"]]["pending"] is None
    assert act(c, call, "freeze_card", "card-1").status_code in (403, 409)  # the worker's late act is refused


def test_every_reason_names_who_ended_the_call():
    assert set(END_REASONS.values()) == {"caller", "agent", "supervisor", "system"}
    assert {"hangup", "closed", "expired"} <= set(END_REASONS)  # the stored rows and the console keep their meaning


# --- the worker: the assistant's end ends the job, with its reason; a caller's hang-up does not

def _entry(monkeypatch):
    ctx = fake_job_ctx(monkeypatch)
    box, built = [], agent.build_session
    monkeypatch.setattr(agent, "build_session", lambda vad, deps: (box.append(deps), built(vad, deps))[1])
    return ctx, box


def _close(monkeypatch, *, reason="", ev=None, mode="active", staff=False):
    ctx, box = _entry(monkeypatch)

    async def go():
        await agent.entrypoint(ctx)
        deps = box[0]
        deps.end_reason, deps.mode = reason, mode
        if staff:
            deps.staff = StaffOnCall()
            deps.staff.joined("agent-human-ann")
        ctx.session.handlers["close"](ev)
        await asyncio.sleep(0.01)
        await run_shutdown(ctx)
    asyncio.run(go())
    return ctx


@pytest.mark.parametrize("reason", sorted(r for r, who in END_REASONS.items() if who == "agent"))
def test_an_assistant_end_ends_the_job_and_reports_why(monkeypatch, reason):
    ctx = _close(monkeypatch, reason=reason)
    assert ctx.shutdown_reason == "agent ended" and ctx.closed_reason == reason


@pytest.mark.parametrize("why, reason", [(CloseReason.ERROR, "agent_fault")])
def test_a_session_the_library_closed_on_errors_ends_the_call(monkeypatch, why, reason):
    ctx = _close(monkeypatch, ev=SimpleNamespace(reason=why))
    assert ctx.shutdown_reason == "agent ended" and ctx.closed_reason == reason


def test_a_caller_who_left_is_reported_and_the_job_ends_with_the_room(monkeypatch):
    ctx = _close(monkeypatch, ev=SimpleNamespace(reason=CloseReason.PARTICIPANT_DISCONNECTED))
    assert ctx.shutdown_reason is None and ctx.closed_reason == "caller_left"


@pytest.mark.parametrize("mode, staff", [("passive", False), ("active", True)])
def test_a_person_on_the_call_keeps_it_when_the_assistant_stops(monkeypatch, mode, staff):
    ctx = _close(monkeypatch, ev=SimpleNamespace(reason=CloseReason.ERROR), mode=mode, staff=staff)
    assert ctx.shutdown_reason is None


# --- each assistant end: its line in full, its reason

def test_silence_says_the_lapse_line_uninterruptible_and_ends_as_lapse(tmp_path):
    h = watched(harness(tmp_path))
    idle(h)
    idle(h)
    assert said(h)[-1] == lines.LAPSE and h.said(lines.LAPSE).allow_interruptions is False
    assert h.closed and h.deps.end_reason == "lapse"


def test_the_caller_speaking_over_the_lapse_line_does_not_cut_it(tmp_path):
    h = watched(harness(tmp_path, audio=1.0))  # a second a sentence
    idle(h)  # STILL_THERE (a second), then 15 s of silence: LAPSE starts
    idle(h, 16.5)
    speech = h.session.current_speech
    assert speech is not None and lines.LAPSE in [s.text for s in h.says][-1:]

    async def barge_in():  # what the caller's speech does to the line being played (the SDK's interrupt, not forced)
        try:
            speech.interrupt()
        except RuntimeError:  # "does not allow interruptions"
            pass
    h.runner.run(barge_in())
    idle(h, 10)
    last = [i for i in h.session.history.items if i.type == "message" and i.role == "assistant"][-1]
    assert last.text_content == lines.LAPSE and not last.interrupted and h.closed


@pytest.mark.parametrize("state", ["staff", "passive"])
def test_the_assistant_never_ends_a_call_a_person_has(tmp_path, state):
    h = watched(harness(tmp_path))
    if state == "staff":
        h.deps.staff = StaffOnCall()
        h.deps.staff.joined("agent-human-ann")
    else:
        h.deps.mode = "passive"

    async def go():
        return end(h.session, "lapse", lines.LAPSE)
    assert h.runner.run(go()) is False
    idle(h, 2)
    assert lines.LAPSE not in said(h) and not h.closed and h.deps.end_reason == ""


def test_model_failures_end_as_agent_fault(tmp_path):
    from test_model_failure import scripted
    h = scripted(tmp_path, ["fail"] * 3)
    for _ in range(3):
        h.run("hi")
    h.runner.run(asyncio.sleep(0.2))
    assert h.closed and h.deps.end_reason == "agent_fault"


@pytest.mark.parametrize("event, reason", [("timeout", "lapse"), ("max_turns", "turn_limit"), ("handoff_lost_card", "flow_end")])
def test_a_flow_end_step_names_the_edge_that_led_there(event, reason):
    from test_worker_flow_engine import d

    async def go():
        e, _ = engine(flow=d("front", seq=0), events=[d("bye", seq=1)])
        await e.start()
        await e.observed({**d("bye", seq=2), "path": [{"step": "front", "event": event, "at": 0}]})
        await tick(10)
        await e.aclose()
        return e
    e = asyncio.run(go())
    assert e.session.shut == [{"drain": True}] and e.session.userdata.end_reason == reason


def test_a_second_flow_hold_ends_as_agent_fault():
    async def go():
        e, _ = engine()
        await e.start()
        await e.hold("graph_mismatch")
        await e.hold("graph_mismatch")
        await e.aclose()
        return e
    e = asyncio.run(go())
    assert e.session.said[-1] == lines.MODEL_CLOSING and e.session.userdata.end_reason == "agent_fault"


def test_no_colleague_says_its_line_in_full_and_ends_as_no_colleague():
    from test_human_unreachable import HUMAN_ONLY, setup
    ctx, said_, _ = setup(HUMAN_ONLY)
    kw = []
    ctx.session.say = lambda text, **k: (said_.append(text), kw.append(k))
    assert asyncio.run(end_call_no_colleague(ctx.userdata, ctx.session))
    assert kw == [{"allow_interruptions": False}] and ctx.userdata.end_hint == "no_colleague"  # the bye step's end takes it


def test_no_colleague_that_could_not_end_forgets_its_reason():
    from test_human_unreachable import HUMAN_ONLY, setup
    ctx, _, eng = setup(HUMAN_ONLY)
    ctx.session.say = lambda text, **k: None

    async def boom(*a, **k):
        raise RuntimeError("call-state down")
    eng.deliver = boom
    assert asyncio.run(end_call_no_colleague(ctx.userdata, ctx.session))
    assert ctx.userdata.end_hint == ""  # a later end (the step's clock, the caller leaving) gives its own reason


@pytest.mark.parametrize("event", ["timeout", "max_turns"])
def test_a_flow_lapse_while_a_person_has_the_call_says_nothing_and_ends_nothing(event):
    from test_worker_flow_engine import d

    async def go():
        e, _ = engine(flow=d("front", seq=0), events=[d("bye", seq=1)])
        e.session.userdata.mode = "passive"
        await e.start()
        await e.observed({**d("bye", seq=2), "path": [{"step": "front", "event": event, "at": 0}]})
        await tick(10)
        await e.aclose()
        return e
    e = asyncio.run(go())
    assert e.session.said == [] and e.session.shut == []
    assert e.session.userdata.end_reason == "" and e.session.userdata.end_hint == ""


def test_the_model_closing_reply_survives_a_barge_in(tmp_path):
    from test_model_failure import ScriptedLLM
    h = harness(tmp_path, llm=ScriptedLLM(["fail"] * 3), audio=1.0)
    from livekit.agents import APIConnectOptions
    h.session.conn_options.llm_conn_options = APIConnectOptions(max_retry=0, timeout=5.0)
    h.closed = []
    h.session.on("close", h.closed.append)
    for _ in range(2):
        h.run("hi")
        idle(h, 3)

    async def third_and_barge_in():  # the third failure: MODEL_CLOSING is the reply; the caller talks over it
        h.session.generate_reply(user_input="hi")
        for _ in range(200):
            await asyncio.sleep(0.01)
            s = h.session.current_speech
            if s is not None and s.allow_interruptions is False or h.deps.end_reason:
                break
        try:
            h.session.current_speech.interrupt()
        except (RuntimeError, AttributeError):
            pass
    h.runner.run(third_and_barge_in())
    idle(h, 10)
    last = [i for i in h.session.history.items if i.type == "message" and i.role == "assistant"][-1]
    assert lines.MODEL_CLOSING in last.text_content and not last.interrupted and h.closed


def test_the_console_knows_every_end_reason():
    import re
    from pathlib import Path
    from synapse.console import calls_api
    pattern = next(m.pattern for m in calls_api.Reason.__metadata__ if hasattr(m, "pattern"))
    labels = (Path(__file__).parent.parent / "synapse/console/web/src/features/wall/messages.ts").read_text()
    for r in END_REASONS:
        assert re.fullmatch(pattern, r), r
        assert re.search(rf"\b{r}: '", labels), r
