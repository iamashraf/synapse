"""The one short ack a knowledge search gets, and the decline line worded by cause (pace.knowledge_ack, lines.KNOWLEDGE_*)."""
import asyncio

import httpx
import pytest
from fake_llm import call, say
from test_knowledge_agents import PREMIER, PREMIER_P, SWIFT, FakeKnowledge, Q, kharness, tool_out
from test_knowledge_filler import ANSWER, SPOKEN, SlowKnowledge

from synapse.guard.patterns import DIGIT_WORDS
from synapse.workers import knowledge, lines, pace


@pytest.fixture(autouse=True)
def _fast_ack(monkeypatch):
    monkeypatch.setenv("SPEECH_ACK_DELAY", "0.3")
    monkeypatch.setenv("SPEECH_KNOWLEDGE_ACK", "1")   # off by default: these test the ack


def _acks(h) -> int:
    return h.tts.requests.count(lines.ACK_WAIT)


def test_the_ack_is_off_by_default_and_on_by_env_at_point_eight():
    s = pace.settings({})
    assert (s.knowledge_ack, s.ack_delay, s.filler_delay) == (False, 0.8, 0.6)
    assert pace.settings({"SPEECH_KNOWLEDGE_ACK": "1", "SPEECH_ACK_DELAY": "1.5"}) == pace.Settings(knowledge_ack=True, ack_delay=1.5)


def test_the_ack_is_short_neutral_and_a_waiting_line_never_an_answer():
    words = lines.ACK_WAIT.lower().rstrip(".").split()
    assert len(words) <= 3 and not set(words) & set(DIGIT_WORDS) and not any(c.isdigit() for c in lines.ACK_WAIT)
    assert lines.ACK_WAIT in lines.FILLERS and lines.ACK_WAIT in lines.fixed_lines()   # warmed, and kept out of the model's context
    source = lines.ack_source(type("D", (), {"call_id": ""})())
    assert [source(0), source(1), source(2)] == [lines.ACK_WAIT, None, None]


def test_a_slow_search_is_acked_once_before_the_answer_and_no_old_filler_plays(tmp_path):
    h = kharness(tmp_path, knowledge=SlowKnowledge({Q: SWIFT}, 0.7), responses=[say(Q, ANSWER)], audio=0.2)
    h.run(Q)
    heard = h.tts.requests
    assert _acks(h) == 1 and heard.index(lines.ACK_WAIT) < heard.index(SPOKEN), heard
    assert not (set(lines.FILLER) | set(lines.FILLER_FIRST)) & set(heard)


def test_an_answer_ready_before_the_ack_delay_gets_no_ack(tmp_path, monkeypatch):
    monkeypatch.setenv("SPEECH_ACK_DELAY", "3.0")
    h = kharness(tmp_path, knowledge={Q: SWIFT}, responses=[say(Q, ANSWER)], audio=0.2)
    h.run(Q)
    assert SPOKEN in h.tts.requests and not lines.FILLERS & set(h.tts.requests)


def test_a_slow_model_after_a_fast_search_still_gets_the_one_ack_before_the_answer(tmp_path):
    """The ack must not switch the slow-model filler off: a fast search, then a model slow to start, would be silence."""
    h = kharness(tmp_path, knowledge={Q: SWIFT}, responses=[say(Q, ANSWER)], audio=0.2)
    h.session.current_agent.grounding._reply_wait = knowledge.FILLER_WORTH_S
    h.run(Q)
    heard = h.tts.requests
    assert _acks(h) == 1 and heard.index(lines.ACK_WAIT) < heard.index(SPOKEN), heard
    assert not (set(lines.FILLER) | set(lines.FILLER_FIRST)) & set(heard)


def test_a_slow_model_after_a_slow_search_does_not_ack_twice(tmp_path):
    h = kharness(tmp_path, knowledge=SlowKnowledge({Q: SWIFT}, 0.7), responses=[say(Q, ANSWER)], audio=0.2)
    h.session.current_agent.grounding._reply_wait = knowledge.FILLER_WORTH_S
    h.run(Q)
    assert _acks(h) == 1


def test_a_prefetch_and_a_tool_search_in_one_turn_ack_once(tmp_path):
    h = kharness(tmp_path, knowledge=SlowKnowledge({Q: SWIFT, "premier swift fee": PREMIER}, 0.6), audio=0.2,
                 responses=[call(Q, "search_knowledge", query="premier swift fee"), say(tool_out(PREMIER_P, start=2), ANSWER)])
    h.run(Q)
    assert len(h.knowledge.calls) == 2 and _acks(h) == 1, h.tts.requests


@pytest.mark.parametrize("text", ["thanks, that's all", "um"])
def test_small_talk_and_hesitation_turns_are_never_acked(tmp_path, text):
    h = kharness(tmp_path, knowledge=SlowKnowledge({}, 0.7), responses=[say(text, "ok")], audio=0.2)
    h.run(text)
    assert not lines.FILLERS & set(h.tts.requests)


def test_an_advice_turn_that_already_said_the_disclosure_is_not_acked(tmp_path):
    q = "Which savings account is best for me?"
    h = kharness(tmp_path, knowledge=SlowKnowledge({q: SWIFT}, 0.7), responses=[say(q, ANSWER)], audio=0.2)
    h.run(q)
    assert lines.ADVICE_DISCLOSURE in h.tts.requests and not lines.FILLERS & set(h.tts.requests)


def test_a_search_inside_the_models_step_as_on_a_hand_off_turn_is_not_acked(tmp_path):
    """llm_node searches with filler=False: a line said there would queue behind the reply, so a hand-off turn has no ack."""
    h = kharness(tmp_path, knowledge=SlowKnowledge({Q: SWIFT}, 0.7), audio=0.2)
    said = []
    h.session.say = lambda text, **kw: said.append(text)
    h.runner.run(h.session.current_agent.grounding.prefetch(Q, filler=False))
    assert said == []


def test_a_search_that_began_earlier_is_acked_at_its_own_clock_not_a_second_delay_later(tmp_path):
    h = kharness(tmp_path, knowledge={})
    said = []
    h.session.say = lambda text, **kw: said.append(text)
    g = h.session.current_agent.grounding

    async def go():
        began = asyncio.get_running_loop().time() - 5.0   # started on the transcript, long before the turn's own prefetch
        await asyncio.wait_for(g._filler_after_delay(began), 0.1)
    h.runner.run(go())
    assert said == [lines.ACK_WAIT]


def test_the_env_off_keeps_the_rotating_filler_for_a_slow_search(tmp_path, monkeypatch):
    monkeypatch.setenv("SPEECH_KNOWLEDGE_ACK", "0")
    monkeypatch.setenv("SPEECH_FILLER_DELAY", "0.3")
    h = kharness(tmp_path, knowledge=SlowKnowledge({Q: SWIFT}, 0.7), responses=[say(Q, ANSWER)], audio=0.2)
    h.run(Q)
    assert h.first_filler() in h.tts.requests and lines.ACK_WAIT not in h.tts.requests


# the decline line, by cause


class Declines(FakeKnowledge):
    def __init__(self, reply):
        super().__init__({Q: SWIFT})
        self.reply = reply

    def handle(self, request):
        if request.url.path == "/search":
            if isinstance(self.reply, Exception):
                raise self.reply
            return self.reply
        return super().handle(request)


def _declined(tmp_path, reply) -> str:
    h = kharness(tmp_path, knowledge=Declines(reply), responses=[say(Q, ANSWER)])
    h.run(Q)
    assert h.llm.requests == []
    return h.assistant_texts()[-1]


def _503(reason=None):
    return httpx.Response(503, json={"detail": "search unavailable", **({"reason": reason} if reason else {})})


@pytest.mark.parametrize("reply", [_503("deadline"), _503("timeout"), _503("no_time"), _503("busy"), _503("overloaded"),
                                   httpx.ReadTimeout("slow")], ids=["deadline", "timeout", "no_time", "busy", "overloaded", "client_timeout"])
def test_a_transient_cause_says_it_is_taking_longer_and_offers_a_person(tmp_path, reply):
    assert _declined(tmp_path, reply) == lines.KNOWLEDGE_SLOW + " " + lines.HUMAN_OFFER


@pytest.mark.parametrize("reply", [_503("breaker_open"), _503("caps_unknown"), _503("unsupported"), _503("error"), _503(), _503("Bad Code!"),
                                   httpx.Response(503, text="x"), httpx.ConnectError("down")],
                         ids=["breaker_open", "no_capabilities", "unsupported", "error", "no_reason", "malformed_reason", "not_json", "connect_error"])
def test_a_cause_that_is_not_transient_says_it_cannot_reach_that_and_never_asks_to_try_again(tmp_path, reply):
    assert _declined(tmp_path, reply) == lines.KNOWLEDGE_DOWN + " " + lines.HUMAN_OFFER


def test_the_decline_lines_carry_no_figure_claim_or_retry_promise():
    for text in (lines.KNOWLEDGE_DOWN, lines.KNOWLEDGE_SLOW):
        low = text.lower()
        assert not any(c.isdigit() for c in text) and not set(low.rstrip(".").split()) & set(DIGIT_WORDS), text
        assert "try again" not in low and "moment" not in low, text
    assert lines.KNOWLEDGE_SLOW in lines.fixed_lines() and lines.KNOWLEDGE_DOWN in lines.fixed_lines()
