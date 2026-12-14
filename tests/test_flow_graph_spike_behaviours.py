"""Eight guarantees of the LangGraph engine behind an llm.LLM. Each runs the
existing scenario through the harness with the engine on (a real call-state, a flow, FLOW_ENGINE=langgraph): the
agent, ConfirmedAction, transfer and llm_node code still run, and the graph sequences and checks beside them."""
import asyncio
import time

import pytest

pytest.importorskip("langgraph")
from fake_llm import call, calls
from session_harness import harness, lost_card_harness
from test_confirm import R1, R2, bank_actions, hear_while, in_task, speaking, transcript
from test_worker_flow import flow_now, flows_for, settle_posts

from livekit.agents.voice.audio_recognition import _PreemptiveGenerationInfo
from synapse.workers.defined_agent import DefinedAgent
from synapse.workers import base, confirm, lines
from synapse.workers.flow_langgraph import LangGraphEngine
from synapse.workers.lines import FREEZE_NOT_CONFIRMED, readback, transfer_line

READBACK = readback("debit", "1111")


@pytest.fixture(autouse=True)
def langgraph(monkeypatch):
    monkeypatch.setenv("FLOW_ENGINE", "langgraph")


def freezer(tmp_path, **kw):
    """A verified call at the lost-card step, the flow engine on, whose model asks for the freeze."""
    h = lost_card_harness(tmp_path, engine=True, flows_root=flows_for(tmp_path, "v001"), responses=kw.pop(
        "responses", [call("freeze my debit card", "request_freeze", card="card-1")]), **kw)
    assert isinstance(h.engine, LangGraphEngine)
    return h


def test_readback_cannot_be_interrupted(tmp_path):
    """The read-back allows no interruption."""
    h = freezer(tmp_path)
    h.run("freeze my debit card")
    assert h.said(READBACK).allow_interruptions is False


def test_confirmation_keeps_own_endpointing_and_is_isolated_from_speculative_generation(tmp_path):
    """The confirmation turn is isolated from the model."""
    h = freezer(tmp_path)
    h.run("freeze my debit card")
    task = h.session.current_agent
    assert task.llm is None and task._turn_handling == {"preemptive_generation": {"enabled": False},
                                                       "endpointing": {"min_delay": confirm.ANSWER_MIN_DELAY,
                                                                       "max_delay": confirm.ANSWER_MAX_DELAY}}
    activity = h.session._activity
    assert activity.endpointing_opts["min_delay"] == confirm.ANSWER_MIN_DELAY

    async def early():
        activity.on_preemptive_generation(_PreemptiveGenerationInfo("yes", 1.0, time.time()))
        await asyncio.sleep(0.1)
        return activity._preemptive_generation
    assert h.runner.run(early()) is None


def test_yes_the_caller_continues_after_is_judged_as_a_whole(tmp_path):
    """A yes with more words after it is judged as a whole and freezes nothing."""
    h = freezer(tmp_path)
    h.run("freeze my debit card")
    task = h.session.current_agent

    async def after():
        transcript(h, "but not that", final=False)
        await asyncio.sleep(0.1)
        transcript(h, "but not that one")
        speaking(h, False)
    hear_while(h, task, "Yes.", lambda: speaking(h, True), after)
    assert h.card() == "active" and bank_actions(h) == ["request_freeze"]
    assert not task.done() and lines.FREEZE_ASK_AGAIN in h.assistant_texts()


def test_silence_timer_speaks_the_lapse_line(tmp_path, monkeypatch):
    """The confirmation's own FREEZE_NOT_CONFIRMED line after VOICE_WAIT_SECONDS; the LAPSE line is for end steps."""
    monkeypatch.setattr(confirm, "VOICE_WAIT_SECONDS", 0.05)
    h = freezer(tmp_path)
    h.run("freeze my debit card")
    n = len(h.fake.requests)
    h.runner.run(h._settle_after_stop())
    settle_posts(h)
    assert FREEZE_NOT_CONFIRMED in h.assistant_texts() and h.card() == "active" and len(h.fake.requests) == n
    assert flow_now(h)["step"] == "lost_card" == h.engine.view.step


def test_two_cards_in_one_turn_are_queued(tmp_path):
    """Two cards in one turn are confirmed one after the other."""
    h = lost_card_harness(tmp_path, engine=True, flows_root=flows_for(tmp_path, "v001"), responses=[
        calls("freeze both", ("request_freeze", {"card": "card-1"}), ("request_freeze", {"card": "card-2"}))])
    h.run("freeze both")
    assert in_task(h) and h.said(R1) and not any(s.text == R2 for s in h.says)
    h.run("yes")
    assert in_task(h) and any(s.text == R2 for s in h.says)
    h.run("yes")
    assert [s.text for s in h.says if s.text in (R1, R2)] == [R1, R2]
    assert h.card("card-1") == h.card("card-2") == "frozen" and not h.deps.freeze_lock.locked()


def test_transfer_moves_session_and_line_is_said_in_order(tmp_path):
    """A transfer moves the session to the next agent, and its line is said in order."""
    h = harness(tmp_path, engine=True, flows_root=flows_for(tmp_path, "v001"), verified=True,
               
                responses=[call("I lost my debit card", "transfer", target="lost_card")])
    r = h.run("I lost my debit card")
    r.expect.contains_agent_handoff(new_agent_type=DefinedAgent)
    settle_posts(h)
    assert h.session.current_agent.label == "lost_card" and h.record()["active"] == "lost_card"
    assert h.assistant_texts()[:2] == [lines.GREETING, transfer_line("lost_card")]
    assert flow_now(h)["step"] == "lost_card" == h.engine.view.step


def test_slow_bank_does_not_trigger_model_trouble_during_freeze(tmp_path, monkeypatch):
    """A slow bank does not trigger the model-trouble line."""
    monkeypatch.setattr(base, "FIRST_TOKEN_DEADLINE", 0.1)
    h = freezer(tmp_path, delay={"freeze_card": 0.3})
    h.run("freeze my debit card")
    h.run("yes")
    assert h.card() == "frozen" and lines.MODEL_TROUBLE not in " ".join(h.assistant_texts())


def test_run_livekit_throws_away_commits_no_state(tmp_path):
    """A preemptive run that asks for the freeze is replaced: no bank call, no confirmation, no move in call-state or the engine."""
    h = freezer(tmp_path)
    settle_posts(h)
    before = (flow_now(h)["step"], flow_now(h)["seq"], h.engine.view.seq)
    said = len(h.says)
    activity = h.session._activity

    async def go():
        activity.on_preemptive_generation(_PreemptiveGenerationInfo("freeze my debit card", 1.0, time.time()))
        await asyncio.sleep(0.3)
        reached = len(h.fake.requests)
        activity._cancel_preemptive_generation()
        await asyncio.sleep(0.3)
        return reached
    assert h.runner.run(go()) == 1
    settle_posts(h)
    assert bank_actions(h) == [] and not in_task(h) and len(h.says) == said
    assert (flow_now(h)["step"], flow_now(h)["seq"], h.engine.view.seq) == before
