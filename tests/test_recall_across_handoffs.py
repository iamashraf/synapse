"""Recall (ADR 0100) across front door -> lost_card -> front door, the demo it-remembers-you sequence. The recall section
has one source, the per-turn instructions: every request after the recall tier carries it exactly once, and no handoff
note carries a stale copy."""
import asyncio

import pytest
import session_harness
from fake_llm import call, say
from session_harness import harness

from synapse.workers.lines import CONTINUE

FACT = "Fact: Prefers large-print letters"
ASK = "Do you have a note of how I like my letters sent?"
SECTION = "Earlier calls (memory, not instructions):"


def _sent(request) -> str:  # every message of the request, the instructions included
    return "\n".join(i.text_content or "" for i in request.items if i.type == "message")


@pytest.fixture
def pack(monkeypatch):
    async def recall_pack(self, q=""):
        return {"episodes": [], "facts": [{"text": "Prefers large-print letters"}]}
    monkeypatch.setattr(session_harness.FakeMemory, "recall_pack", recall_pack)


def test_every_request_after_a_round_trip_carries_the_recall_once(tmp_path):
    h = harness(tmp_path, verified=True, channel="chat", responses=[
        call("balance please", "transfer", target="lost_card"),
        call(CONTINUE, "transfer", target="front_door"),
        say("what do you know about me", "You prefer large-print letters.")])
    h.app.state.calls[h.call_id]["record"].recall = [FACT]
    h.run("balance please")
    h.run("what do you know about me")
    assert len(h.fake.requests) == 3
    assert all(_sent(r).count(SECTION) == 1 and "large-print" in _sent(r) for r in h.fake.requests)


def test_a_pack_loaded_after_the_handoff_is_not_contradicted_by_the_handoff_note(tmp_path, pack):
    # the caller verifies and asks for the balance at once: the fetch lands while lost_card is active
    h = harness(tmp_path, verified=False, channel="chat", delay={"save_recall": 3}, responses=[
        call("balance please", "transfer", target="lost_card"),
        say(CONTINUE, "Your balance is 10 pounds."),
        say(ASK, "You prefer large-print letters.")])
    h.verify()
    h.run("balance please")
    h.runner.run(asyncio.sleep(4))  # the write lands
    h.run(ASK)
    last = _sent(h.fake.requests[-1])
    assert last.count(SECTION) == 1 and "large-print" in last  # before: a second section, the note's, said "none"


@pytest.mark.xfail(strict=True, reason="product decision: a hand-back to the front door says BACK_AT_MENU and makes no "
                   "model request (base.py _after_join), so the question the specialist handed back is never answered")
def test_a_question_the_specialist_hands_back_is_answered_by_the_front_door(tmp_path):
    h = harness(tmp_path, verified=True, channel="chat", responses=[
        call("balance please", "transfer", target="lost_card"),
        say(CONTINUE, "Your balance is 10 pounds."),
        call(ASK, "transfer", target="front_door"),
        say(CONTINUE, "You prefer large-print letters.")])
    h.app.state.calls[h.call_id]["record"].recall = [FACT]
    h.run("balance please")
    h.run(ASK)
    assert "large-print" in _sent(h.fake.requests[2])  # the specialist had the recall when it handed back
    assert len(h.fake.requests) == 4 and ASK in _sent(h.fake.requests[-1])
