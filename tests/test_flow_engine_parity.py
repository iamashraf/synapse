"""Engine parity, offline: the same scripted call run through the direct and the LangGraph engine (the real call-state app in
process, the scripted model, no network) must leave the same record. Step sequence, tool calls and the tools offered per
model request, handoff and hand-back, a cut-off reply, and an error path. The live version is e2e/parity-live.mjs."""
import asyncio

import pytest

pytest.importorskip("langgraph")
from fake_llm import call, say
from session_harness import harness, lost_card_harness
from test_worker_flow import events, flow_now, flows_for, settle_posts
from test_worker_flow_turns import LONG, freezer

from synapse.workers import lines

KINDS = ("direct", "langgraph")


def record(h) -> dict:
    """What a caller and the auditor can tell apart: nothing here may depend on the engine."""
    fns = [(i.name, i.arguments) for i in h._items() if i.type == "function_call"]
    outs = [i.output for i in h._items() if i.type == "function_output" or i.type == "function_call_output"]
    said, spoken = h.assistant_texts(), [(t["interrupted"], t["chars"]) for t in flow_now(h)["path"] if t["event"] == "spoken"]
    if getattr(h, "cut_off", False):  # where the caller cuts in is timing: compare that each reply was cut, and that its chars are its own committed text
        spoken = [(i, c == len(said[k])) for k, (i, c) in enumerate(spoken)]
        said = [t[:0] for t in said]
    return {
        "said": said, "tool_calls": fns, "tool_outputs": outs,
        "tools_offered": sorted({tuple(t) for t in h.fake.tools}),  # which tool sets the model was offered; a load-dependent preemptive request adds a repeat, not a new set
        "events": events(h), "step": flow_now(h)["step"], "engine_step": h.engine.view.step, "agent": type(h.session.current_agent).__name__,
        "spoken": spoken,
        "audit": [(r["action"], r["outcome"]) for r in h.audit() if "action" in r],
    }


def turn(h, text):
    """One caller turn, then the background posts (entered, spoken) land before the next one, as seconds of real time make them."""
    h.run(text)
    settle_posts(h)


def handoff(tmp_path):
    h = harness(tmp_path, engine=True, flows_root=flows_for(tmp_path), verified=True,
                responses=[call("x", "transfer", target="lost_card"), say(lines.CONTINUE, "I can help.")])
    turn(h, "x")
    return h


def hand_back(tmp_path):
    h = freezer(tmp_path, "v002", responses=[call("freeze my debit card", "request_freeze", card="card-1"),
                                             call("take me back to the menu", "transfer", target="front_door"),
                                             say(lines.CONTINUE, "How can I help?")])
    turn(h, "freeze my debit card")
    turn(h, "yes")
    turn(h, "take me back to the menu")
    turn(h, "hello again")  # resume: the front door answers after the hand-back
    return h


def confirm_no(tmp_path):
    h = freezer(tmp_path, "v002")
    turn(h, "freeze my debit card")
    turn(h, "no")
    return h


def cut_off(tmp_path):
    h = harness(tmp_path, engine=True, flows_root=flows_for(tmp_path), audio=1.0, responses=[say("hello", LONG)])

    async def go():
        run = h.session.run(user_input="hello")
        while not any(t == "first_frame" for t, _ in h.speaker.log[1:]):
            await asyncio.sleep(0.01)
        await asyncio.sleep(0.5)
        await h.session.interrupt(force=True)
        await run
    h.runner.run(go())
    h.cut_off = True
    return h


def bank_down(tmp_path):  # the yes reaches call-state, the bank action then fails: the error path
    h = freezer(tmp_path, "v002", fail_on="confirm_freeze")
    turn(h, "freeze my debit card")
    turn(h, "yes")
    return h


SCENARIOS = {"handoff": handoff, "hand_back_resume": hand_back, "confirm_no": confirm_no, "cut_off_reply": cut_off,
             "error_path": bank_down}


@pytest.fixture
def run_on(tmp_path, monkeypatch):
    def run(name, kind):
        monkeypatch.setenv("FLOW_ENGINE", kind)
        (tmp_path / name / kind).mkdir(parents=True, exist_ok=True)
        monkeypatch.setenv("STATE_DB", str(tmp_path / name / kind / "state.db"))  # a fresh bank per run, or the second run finds the card frozen
        h = SCENARIOS[name](tmp_path / name / kind)
        settle_posts(h)
        h.runner.run(asyncio.sleep(0.3))  # four turns of background posts, longer than one turn's 0.1 s
        rec = record(h)
        assert type(h.engine).__name__ == ("DirectEngine" if kind == "direct" else "LangGraphEngine")
        return rec
    return run


@pytest.mark.parametrize("name", SCENARIOS)
def test_the_two_engines_leave_the_same_record(name, run_on):
    a, b = run_on(name, "direct"), run_on(name, "langgraph")
    for key in a:  # one assert per field, so a failure names it
        assert a[key] == b[key], f"{name}: {key} differs: direct {a[key]} | langgraph {b[key]}"


@pytest.mark.slow  # runs every parity scenario
def test_the_scenarios_are_not_empty(run_on):
    """Guard against a vacuous pass: each scenario moved something."""
    r = {n: run_on(n, "direct") for n in SCENARIOS}
    assert r["handoff"]["agent"] == "LostCard" and ("transfer" in [n for n, _ in r["handoff"]["tool_calls"]])
    assert r["hand_back_resume"]["agent"] == "FrontDoor" and r["hand_back_resume"]["step"] == "front"
    assert r["error_path"]["agent"] == "LostCard" and "ok" not in r["error_path"]["events"]  # the freeze failed, the call went on
    assert r["confirm_no"]["events"][-1] == "no" and r["cut_off_reply"]["spoken"][-1] == (True, True)
