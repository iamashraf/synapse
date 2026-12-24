"""escalation-waiting-r: flag-on escalation and waiting SHOULDs (each test written red first)."""
import asyncio
import logging
from types import SimpleNamespace

import pytest
from fake_llm import call
from livekit.agents import StopResponse
from session_harness import Down, lost_card_harness

from synapse.callstate.limits import InMemoryCallLimiter
from synapse.workers import fixed_audio, lines
from synapse.workers.escalation_lines import ESCALATION
from synapse.workers.human import make_request_human_tool
from synapse.workers.waiting import DirectivePump, gate, set_mode
from tests.test_staff_escalation import World
from tests.test_waiting_mode import ans, run_pump as _run_pump

pytestmark = pytest.mark.anyio


async def run_pump(answers):
    return await asyncio.wait_for(_run_pump(answers), 3)  # a pump that dies on a bad answer never sets the stop event


@pytest.fixture
def anyio_backend():
    return "asyncio"


# 1. {"directives": None} must not kill the pump or the tool

async def test_pump_survives_a_null_directives_list_and_still_follows_the_mode():
    pump, _, spoken, modes = await run_pump([{"directives": None, "mode": "waiting"}, ans("waiting", 1)])
    assert modes == ["waiting", "waiting"] and spoken == [ESCALATION["queued"]]


def _tool_ctx(client, pump=None):
    said = []
    ag = SimpleNamespace(_claim=None, _claim_turn=lambda k: True)
    deps = SimpleNamespace(client=client, pump=pump, mode="active", waiting_told=False)
    return deps, said, SimpleNamespace(userdata=deps, session=SimpleNamespace(say=said.append, current_agent=ag))


async def test_request_human_with_null_directives_does_not_say_unavailable():
    class C:
        async def escalate(self, *a):
            return {"directives": None, "mode": "waiting"}
    deps, said, ctx = _tool_ctx(C())
    with pytest.raises(StopResponse):
        await make_request_human_tool()(ctx, reason="asked_for_person")
    assert said == [] and deps.mode == "waiting"


# 2. mode is validated against the closed set

async def test_pump_ignores_a_mode_outside_the_closed_set():
    pump, _, _, modes = await run_pump([{"directives": [], "mode": "bogus"}, ans("waiting")])
    assert modes == ["waiting"] and pump.mode == "waiting"


async def test_request_human_ignores_a_mode_outside_the_closed_set():
    class C:
        async def escalate(self, *a):
            return {"directives": [], "mode": "bogus"}
    deps, _, ctx = _tool_ctx(C())
    with pytest.raises(StopResponse):
        await make_request_human_tool()(ctx, reason="asked_for_person")
    assert deps.mode == "active"


def test_set_mode_refuses_an_unknown_mode():
    d = SimpleNamespace(mode="waiting", waiting_told=True)
    set_mode(d, "bogus")
    assert d.mode == "waiting" and d.waiting_told is True


# 4. escalation lines are fixed lines, and the cap is stated

def test_every_constant_escalation_line_is_a_fixed_line():
    constant = [t for t in ESCALATION.values() if "{" not in t]
    assert len(constant) == len(ESCALATION) == 11 and set(constant) <= set(lines.fixed_lines())  # no line names a person: "accepted" is fixed too
    assert len(fixed_audio.sentences()) == 146  # ACK_LINE and KNOWLEDGE_SLOW add two (146); PAST_DOWN and PAST_NONE add two (144); UNCLEAR_LINE for a hesitation-only turn adds one (142); the accepted line, now fixed, adds one (141); NO_COLLEAGUE is warmed (140); the holding line now opens with its own sentence, not the shared "One moment, please." (139); main escalation_limit question adds one (138); the escalation "holding" line adds one (137); LOOP_STUCK and LOOP_END add three (136); the brand rename merged one line with another (was 134); CHANGE_DONE adds one new sentence (134); the http write lines (CHANGE_*) add five (133); ANSWER_LOST adds two (131); ORDER_OTHER_DROPPED adds one (128); TOOL_UNAVAILABLE adds one (128); FAULT_NO_TEAM adds one (127); the fault handoff lines add six, RESUME_FAILED and MODEL_UNAVAILABLE take three (126); the filler rewrite adds one (123); FEEDBACK_ASK and GOODBYE add two (122); STILL_THERE adds one (120); TURN_LIMIT adds two (119); the take-over line adds two sentences (117); was 105, then 114; the escalation cap line adds one (115); FILTER_APOLOGY now reuses MODEL_TROUBLE (112); "transferred" adds one new sentence, its second is the queued line's (113); ENTRY_ASK joins the set (114); the multi-sentence lines are cached per sentence


# 5. "queued" is not spoken twice

async def test_request_human_does_not_repeat_a_directive_the_pump_already_spoke():
    class C:
        async def escalate(self, *a):
            return {"directives": [{"seq": 1, "key": "queued"}], "mode": "waiting"}
    pump = DirectivePump(None, None, lambda m: None)
    pump.after = 1  # the pump's own long poll got there first and said it
    deps, said, ctx = _tool_ctx(C(), pump)
    with pytest.raises(StopResponse):
        await make_request_human_tool()(ctx, reason="asked_for_person")
    assert said == []


# 6. waiting_told resets when the wait ends

async def test_cancel_resets_waiting_told_so_a_second_wait_is_told_again():
    class C:
        async def cancel_escalation(self):
            return {}
    d = SimpleNamespace(mode="waiting", client=C(), waiting_told=True)
    await gate(d, "never mind")
    assert d.mode == "active" and d.waiting_told is False


def test_set_mode_active_resets_waiting_told_and_waiting_keeps_it():
    d = SimpleNamespace(mode="waiting", waiting_told=True)
    set_mode(d, "waiting")
    assert d.waiting_told is True
    set_mode(d, "active")
    assert d.mode == "active" and d.waiting_told is False


# 3. call_ended is guarded and reached from the watcher and the expiry

@pytest.fixture
def w(tmp_path, monkeypatch):
    return World(tmp_path, monkeypatch)


def _call(w):
    cid = w.c.post("/calls").json()["call_id"]
    return cid, {"Authorization": f"Bearer {w.app.state.calls[cid]['worker_token']}"}


@pytest.mark.parametrize("route", ["end", "closed"])
def test_an_engine_failure_never_fails_the_hang_up(w, monkeypatch, route):
    cid, h = _call(w)

    def boom(_):
        raise RuntimeError("engine down")
    monkeypatch.setattr(w.app.state.escalation, "call_ended", boom)
    r = w.c.post(f"/calls/{cid}/{route}", headers=h)
    assert r.status_code == 200 and w.app.state.calls[cid]["state"] == "ended"


def test_the_watcher_ending_a_call_tells_the_engine(w, monkeypatch):
    cid, _ = _call(w)
    seen = []
    monkeypatch.setattr(w.app.state.escalation, "call_ended", seen.append)
    w.app.state.watcher.end_call(cid, "no agent")
    assert seen == [cid]


def test_the_expiry_reaper_ending_a_call_tells_the_engine(tmp_path, monkeypatch):
    lim = InMemoryCallLimiter(10, 60.0, 100, 600.0, 100, 100)
    w = World(tmp_path, monkeypatch, limiter=lim)
    cid, _ = _call(w)
    seen = []
    monkeypatch.setattr(w.app.state.escalation, "call_ended", seen.append)
    monkeypatch.setattr(lim, "take_lapsed", lambda now: [cid])
    w.c.post("/calls")  # a new call runs the reaper first
    assert w.app.state.calls[cid]["state"] == "ended" and seen == [cid]


# 7. bank_down: fixed code in the log, and call-state is told "failed" after an ambiguous timeout

class TimeoutBank(Down):
    def __init__(self):
        self.posted = []

    async def request_freeze(self, *a, **k):
        raise asyncio.TimeoutError()

    async def request_order_card(self, *a, **k):
        raise asyncio.TimeoutError()

    async def get_flow(self):
        return {"type": "confirm", "step": "c", "seq": 3}

    async def flow_event(self, event, step, seq):
        self.posted.append(event)


@pytest.mark.parametrize("tool", ["request_freeze", "order_replacement_card"])
def test_a_timed_out_request_tells_call_state_failed_and_says_bank_down(tmp_path, caplog, tool):
    bank = TimeoutBank()
    h = lost_card_harness(tmp_path, responses=[call("go", tool, card="card-1")], client=bank)
    with caplog.at_level(logging.WARNING):
        h.run("go")
    assert bank.posted == ["failed"]
    assert [s.text for s in h.says if s.text != lines.GREETING] == [lines.BANK_DOWN]
    assert any("code=bank_unreachable" in r.getMessage() for r in caplog.records)
    assert any("error=TimeoutError" in r.getMessage() for r in caplog.records if "bank_down" in r.getMessage())  # the class, never the text
