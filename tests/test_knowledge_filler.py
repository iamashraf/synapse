"""The knowledge specialists' filler: at most one per turn, heard before the answer, never after it.

A line said while the reply is generating queues behind the reply (agent_activity._scheduling_task waits for the current
speech), so the filler for a slow model is said before the reply starts. It is said only when the agent's last reply
took a waiting line's length to start (knowledge.FILLER_WORTH_S): before a faster reply the line only makes the answer
later (1.83 s at the median on live calls). The prefetch and the search tool share one count, so the first line is
never said twice in a turn."""
import asyncio
import json

import httpx
import pytest
from fake_llm import call, say
from test_knowledge_agents import PREMIER, PREMIER_P, FakeKnowledge, Q, SWIFT, kharness, tool_out

from synapse.workers import knowledge, knowledge_client, knowledge_search, lines

ANSWER = "A SWIFT payment costs £15 [1]."
SPOKEN = "A SWIFT payment costs £15."


@pytest.fixture(autouse=True)
def _delay(monkeypatch):
    monkeypatch.setenv("SPEECH_FILLER_DELAY", "0.3")
    monkeypatch.setenv("SPEECH_KNOWLEDGE_ACK", "0")  # these test the legacy rotation; test_knowledge_ack.py the default
    monkeypatch.delenv("SPEECH_FILLER_VARIANTS", raising=False)


class SlowKnowledge(FakeKnowledge):
    """Every search answers `seconds` late, as a loaded knowledge service does."""

    def __init__(self, results, seconds):
        super().__init__(results)
        self.seconds = seconds

    async def ahandle(self, request):
        if request.url.path == "/search":
            await asyncio.sleep(self.seconds)
        return self.handle(request)

    def client(self, call_id, agent):
        return knowledge_client.KnowledgeClient(call_id, "tok", agent=agent, base_url="http://k", transport=httpx.MockTransport(self.ahandle))


def _heard(h) -> list[str]:
    return h.tts.requests


def _slow_model(h, seconds: float = knowledge.FILLER_WORTH_S) -> None:
    """The agent's last reply took `seconds` to its first text."""
    h.session.current_agent.grounding._reply_wait = seconds


@pytest.mark.parametrize("last", [None, knowledge.FILLER_WORTH_S - 0.01])
def test_a_fast_model_gets_no_filler_the_answer_is_heard_first(tmp_path, last):
    h = kharness(tmp_path, knowledge={Q: SWIFT}, responses=[say(Q, ANSWER)], audio=0.2)
    g = h.session.current_agent.grounding
    assert g._reply_wait is None  # no reply yet: not known to be slow
    _slow_model(h, last)
    h.run(Q)
    heard = _heard(h)
    assert SPOKEN in heard and not lines.FILLERS & set(heard), heard
    assert g._reply_wait is not None and g._reply_wait != last  # measured on the reply just given


def test_after_a_slow_reply_a_fast_search_gets_the_filler_before_the_answer(tmp_path):
    h = kharness(tmp_path, knowledge={Q: SWIFT}, responses=[say(Q, ANSWER)], audio=0.2)
    _slow_model(h)
    h.run(Q)
    heard = _heard(h)
    assert heard.count(h.first_filler()) == 1 and heard.index(h.first_filler()) < heard.index(SPOKEN), heard


@pytest.mark.slow
def test_a_slow_prefetch_and_a_slow_tool_search_say_the_first_filler_once(tmp_path):
    h = kharness(tmp_path, knowledge=SlowKnowledge({Q: SWIFT, "premier swift fee": PREMIER}, 0.6), audio=0.2,
                 responses=[call(Q, "search_knowledge", query="premier swift fee"), say(tool_out(PREMIER_P, start=2), ANSWER)])
    h.run(Q)
    heard = _heard(h)
    assert len(h.knowledge.calls) == 2 and heard.count(h.first_filler()) == 1, heard
    assert all(heard.index(f) < heard.index(SPOKEN) for f in lines.FILLERS if f in heard), heard


@pytest.mark.slow
def test_a_search_inside_the_model_step_never_queues_a_filler_after_the_answer(tmp_path, monkeypatch):
    monkeypatch.setattr(knowledge, "PLACEMENT", "llm_node")
    h = kharness(tmp_path, knowledge=SlowKnowledge({Q: SWIFT}, 0.6), responses=[say(Q, ANSWER)], audio=0.2)
    h.run(Q)
    heard = _heard(h)
    assert SPOKEN in heard and not any(heard.index(f) > heard.index(SPOKEN) for f in lines.FILLERS if f in heard), heard


def test_a_typed_turn_gets_no_filler(tmp_path):
    h = kharness(tmp_path, knowledge={Q: SWIFT}, responses=[say(Q, ANSWER)], channel="chat")
    h.run(Q)
    assert not lines.FILLERS & set(h.assistant_texts())


def test_the_model_never_sees_the_filler_lines(tmp_path):
    h = kharness(tmp_path, knowledge={Q: SWIFT}, responses=[say(Q, ANSWER), say(Q, ANSWER)])
    _slow_model(h)
    h.run(Q)
    _slow_model(h)
    h.run(Q)
    assert h.first_filler() in h.assistant_texts()
    assert not any(i.type == "message" and i.text_content in lines.FILLERS for r in h.llm.requests for i in r.items)


def test_the_turns_first_audio_is_the_answers_not_the_fillers(tmp_path):
    h = kharness(tmp_path, knowledge={Q: SWIFT}, responses=[say(Q, ANSWER)], audio=0.3)
    taken = []

    @h.session.on("conversation_item_added")
    def _(ev):
        if h.evidence.answers(ev.item):
            taken.append((ev.item.text_content, h.evidence.take(ev.item)))
    _slow_model(h)
    h.run(Q)
    assert h.first_filler() in h.assistant_texts() and not [t for t, _ in taken if t in lines.FILLERS]
    (answer,) = [timed for t, timed in taken if t.startswith(SPOKEN)]
    assert answer["first_audio_s"] >= 0.3


def test_a_prefetch_past_its_budget_says_the_fixed_down_line(tmp_path, monkeypatch):
    monkeypatch.setattr(knowledge_search, "PREFETCH_BUDGET", 0.2)
    h = kharness(tmp_path, knowledge=SlowKnowledge({Q: SWIFT}, 0.8), responses=[say(Q, ANSWER)], audio=0.2)
    h.run(Q)
    assert h.assistant_texts()[-1] == lines.KNOWLEDGE_SLOW + " " + lines.HUMAN_OFFER and h.llm.requests == []   # our own budget ran out: transient


class PastRefusedKnowledge(FakeKnowledge):
    """A knowledge service that answers a search with its past-period refusal (503, the detail the worker reads)."""

    def handle(self, request):
        return httpx.Response(503, json={"detail": knowledge_client.PAST_DETAIL, "note": "The earliest edition on file is in force from 2025-01-01."})


class RecordingKnowledge(FakeKnowledge):
    """Keeps each /search body it is sent, and answers with a given response."""

    def __init__(self, replies, response):
        super().__init__(replies)
        self.response, self.seen = response, []

    def handle(self, request):
        self.seen.append(json.loads(request.content))
        return self.response


QY = "what did a SWIFT payment cost in 2025"


def test_the_worker_sends_the_period_it_read_from_the_callers_words_and_the_masked_query_carries_none(tmp_path):   # NM3, through mask_search
    k = RecordingKnowledge({}, httpx.Response(200, json=SWIFT))
    h = kharness(tmp_path, knowledge=k, responses=[say(QY, ANSWER)])
    h.run(QY)
    assert k.seen and k.seen[0]["past"] == {"start": "2025-01-01", "end": "2025-12-31"} and "2025" not in k.seen[0]["query"]


def test_a_period_is_never_sent_while_the_caller_is_saying_a_date_of_birth(tmp_path):   # the mask withholds dates and digits then: the window must not carry them past it
    q = "my date of birth is 3 March 1985 and what did a SWIFT payment cost in 2025"
    k = RecordingKnowledge({}, httpx.Response(200, json=SWIFT))
    h = kharness(tmp_path, knowledge=k, responses=[say(q, ANSWER)])
    h.run(q)
    assert k.seen and k.seen[0]["past"] == {} and "1985" not in json.dumps(k.seen[0]) and "2025" not in json.dumps(k.seen[0])


def test_a_present_question_with_an_amount_sends_no_period(tmp_path):
    q = "can I transfer 2000 pounds today"
    k = RecordingKnowledge({}, httpx.Response(200, json=SWIFT))
    h = kharness(tmp_path, knowledge=k, responses=[say(q, ANSWER)])
    h.run(q)
    assert k.seen and "past" not in k.seen[0]


def test_a_period_before_the_record_is_said_plainly_with_where_it_starts_and_is_no_outage(tmp_path):   # m-new-3
    reply = httpx.Response(404, json={"detail": knowledge_client.NO_EDITION_DETAIL, "note": "The earliest edition on file is in force from 2025-01-01."})
    h = kharness(tmp_path, knowledge=RecordingKnowledge({}, reply), responses=[say(QY, ANSWER)])
    h.run(QY)
    said = h.assistant_texts()[-1]
    assert said.startswith(lines.PAST_NONE + " The earliest edition on file is in force from 2025-01-01.") and h.llm.requests == []
    assert not said.startswith((lines.PAST_DOWN, lines.KNOWLEDGE_DOWN))   # service_alerts counts only the down lines


def test_a_past_edition_the_service_could_not_retrieve_says_so_and_offers_a_person_never_that_it_does_not_exist(tmp_path):
    h = kharness(tmp_path, knowledge=PastRefusedKnowledge({Q: SWIFT}), responses=[say(Q, ANSWER)])
    h.run(Q)
    assert h.assistant_texts()[-1] == lines.PAST_DOWN + " " + lines.HUMAN_OFFER and h.llm.requests == []
    assert "not have" not in lines.PAST_DOWN and "no such" not in lines.PAST_DOWN


def test_a_plain_503_still_says_the_ordinary_down_line(tmp_path):
    class Down(FakeKnowledge):
        def handle(self, request):
            return httpx.Response(503, json={"detail": "search unavailable"})
    h = kharness(tmp_path, knowledge=Down({Q: SWIFT}), responses=[say(Q, ANSWER)])
    h.run(Q)
    assert h.assistant_texts()[-1] == lines.KNOWLEDGE_DOWN + " " + lines.HUMAN_OFFER
