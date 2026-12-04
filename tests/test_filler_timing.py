"""When the slow-tool filler plays: not for a fast call, in order with the answer, never overlapping it, and without
repeating after the caller cuts in. A real clock and a fake voice (tests/fake_audio.py); margins are at least 0.4 s."""
import asyncio

import pytest
from fake_llm import call
from session_harness import lost_card_harness

from synapse.workers import lines

pytestmark = pytest.mark.slow  # fillers and slow bank calls on the real clock

DELAY = "1.0"  # SPEECH_FILLER_DELAY for these tests: wide margins either side of it


@pytest.fixture(autouse=True)
def _delay(monkeypatch):
    monkeypatch.setenv("SPEECH_FILLER_DELAY", DELAY)
    monkeypatch.delenv("SPEECH_FILLER_VARIANTS", raising=False)


def _cards(tmp_path, seconds, **kw):
    return lost_card_harness(tmp_path, delay={"list_cards": seconds}, responses=[call("my cards", "list_cards")], **kw)


def test_a_call_that_returns_before_the_delay_speaks_no_filler(tmp_path):
    h = _cards(tmp_path, 0.5, audio=0.3)
    h.run("my cards")
    assert h.first_filler() not in h.assistant_texts() and h.first_filler() not in h.tts.requests


def test_a_call_just_past_the_delay_gets_one_filler_that_never_overlaps_the_answer(tmp_path):
    h = _cards(tmp_path, 1.4, audio=0.5)
    h.run("my cards")
    assert h.assistant_texts().count(h.first_filler()) == 1
    kinds = [k for k, _ in h.speaker.log]
    assert kinds and kinds[0] == "first_frame" and all(a != b for a, b in zip(kinds, kinds[1:])), kinds  # one segment at a time


def test_the_filler_comes_before_the_banks_down_line(tmp_path):
    h = lost_card_harness(tmp_path, delay={"list_cards": 1.4}, fail_on="list_cards", audio=0.3,
                          responses=[call("my cards", "list_cards")])
    h.run("my cards")
    heard = h.tts.requests  # the sentences the voice was asked for, in order
    assert heard.index(h.first_filler()) < heard.index(lines.BANK_DOWN.split(". ")[0] + ".")


def test_a_caller_cutting_in_during_the_filler_is_answered_and_the_filler_does_not_repeat(tmp_path):
    h = lost_card_harness(tmp_path, delay={"list_cards": 3.2}, audio=0.8,
                          responses=[call("my cards", "list_cards")])

    async def go():
        run = asyncio.ensure_future(h.session.run(user_input="my cards"))
        for _ in range(400):  # until the filler is playing
            if h.first_filler() in h.tts.requests and h.speaker.log and h.speaker.log[-1][0] == "first_frame":
                break
            await asyncio.sleep(0.01)
        h.session.current_speech.interrupt(force=True)  # the filler's own speech, as the caller's voice would cut it
        await run
    h.runner.run(go())
    assert h.tts.requests.count(h.first_filler()) == 1 and "playout_end" in [k for k, _ in h.speaker.log]
    h.run("hello")  # the next turn is taken and answered as usual
    assert h.tts.requests.count(h.first_filler()) == 1 and lines.FILLER[1] not in h.tts.requests


def test_a_waiting_mode_turn_speaks_no_filler(tmp_path):
    h = _cards(tmp_path, 1.4, audio=0.3)
    h.deps.mode = "waiting"
    h.run("my cards")
    assert not lines.FILLERS & set(h.assistant_texts())


def test_a_call_shorter_than_the_set_delay_gets_no_filler_even_past_the_default(tmp_path):
    h = _cards(tmp_path, 0.8, audio=0.3)  # past FILLER_DELAY (0.6) but inside SPEECH_FILLER_DELAY (1.0)
    h.run("my cards")
    assert h.first_filler() not in h.assistant_texts() and h.first_filler() not in h.tts.requests
