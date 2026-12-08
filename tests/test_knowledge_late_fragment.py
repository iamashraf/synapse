"""A finished knowledge answer is never lost in silence: it is heard, or the caller is told and the record says not_spoken.

The owner's test call (products_loans): the caller's question reached the agent as two speech-to-text finals, the second
after the turn was committed, so the library made it a second turn. That turn's cited answer was written, recorded as
cited, and never played. These spoken-session tests show the split, and two ways a written answer is cut before its first
audio: the caller's voice with no words over a line that cannot pause, and a short "okay" while the answer waits."""
import asyncio
import json

import fake_audio
import virtual_clock
import voice_session
from fake_llm import FakeLLM, FakeLLMStream, say
from fake_stt import FakeUserSpeech
from knowledge_fakes import psg
from test_knowledge_agents import FakeEscalate, FakeKnowledge, ok
from verify_harness import OneClockSTT, verify_harness
from voice_session import STT_DELAY, Speech, run_voice_session

from synapse.studio.load_agent import load_agent
from synapse.workers.lines import ACK_LINE, ANSWER_LOST

ELIG_P = psg("credit-card-standard#2", text="You can apply for the Standard Credit Card if you are 18 or over and earn £10,000 a year.",
             document="Standard Credit Card")
FIRST, LATE = "Who can apply for the standard credit card?", "And what income do I need?"
ANSWER_A = "You must be 18 or over to apply [1]."
ANSWER_B = "You need to earn £10,000 a year [2]."  # the late turn's search numbers on from the first


class SlowStream(FakeLLMStream):
    async def _run(self) -> None:
        await asyncio.sleep(self._fake.seconds)  # a real model takes a moment
        await super()._run()

    def _key(self) -> str:  # the caller's last words: a system update can come after them
        return next(i.text_content for i in reversed(self.chat_ctx.items) if i.type == "message" and i.role == "user"
                    and not (i.text_content or "").startswith("Text inside"))


class SlowLLM(FakeLLM):
    def __init__(self, responses, seconds: float):
        super().__init__(responses)
        self.seconds = seconds

    def chat(self, *, chat_ctx, tools=None, conn_options=None, **kw):
        self.requests.append(chat_ctx.copy())
        self.tools.append(sorted(t.id for t in tools or []))
        return SlowStream(self, chat_ctx=chat_ctx, tools=tools or [], conn_options=conn_options)


class _LateChunked(fake_audio._Chunked):
    async def _run(self, output_emitter) -> None:
        await asyncio.sleep(3.0)
        await super()._run(output_emitter)


class SlowAnswerVoice(fake_audio.FakeTTS):
    """An answer's first audio takes 3 s (a local voice under load); fixed lines come at once."""
    def synthesize(self, text, *, conn_options=fake_audio.DEFAULT_API_CONNECT_OPTIONS):
        if "18 or over" not in text:
            return super().synthesize(text, conn_options=conn_options)
        self.requests.append(text)
        return _LateChunked(tts=self, input_text=text, conn_options=conn_options)


def run(tmp_path, *, stt: list[FakeUserSpeech], vad: list[Speech], responses, model_seconds=0.3, can_pause=False):
    h = verify_harness(tmp_path, embedder=None, enrolled={}, tier="strong_verified")
    fk = FakeKnowledge({FIRST: ok(ELIG_P), LATE: ok(ELIG_P)})

    async def go():
        await h._ready()
        h.deps.knowledge = fk.client(h.call_id, "products_loans")
        h.deps.client = FakeEscalate(h.real)
        try:
            return await run_voice_session(load_agent("products_loans")(), vad, llm=SlowLLM(responses, model_seconds), userdata=h.deps,
                                           stt=OneClockSTT(fake_user_speeches=stt), settle=12.0, tts_seconds=1.0, can_pause=can_pause)
        finally:
            await h.http.aclose()
            await h.real.aclose()
    r = virtual_clock.run(go())
    heard = [(i["content"][0] if i.get("content") else "") for i in json.loads(r.history)["items"]
             if i.get("type") == "message" and i["role"] == "assistant"]
    return heard, fk.records


def heard_line(heard: list[str], line: str) -> bool:
    return any(line in h for h in heard)


def test_a_late_fragment_is_a_second_turn_whose_answer_is_heard(tmp_path):
    """The split as the call had it: the first turn's reply is still being written when the late final commits a second
    turn, so the first is dropped unfinished (no record) and the second is answered and heard."""
    stt = [FakeUserSpeech(start_time=0.2, end_time=1.6, transcript=FIRST, stt_delay=STT_DELAY),
           FakeUserSpeech(start_time=1.6, end_time=1.6, transcript=LATE, stt_delay=3.0)]
    heard, records = run(tmp_path, stt=stt, vad=[Speech(FIRST, 0.2, 1.6)], responses=[say(FIRST, ANSWER_A), say(LATE, ANSWER_B)],
                         model_seconds=1.5)
    assert [(r["status"], r["question"]) for r in records] == [("cited", LATE)]
    assert heard_line(heard, "You need to earn £10,000 a year.") and not heard_line(heard, ANSWER_LOST)


def test_voice_with_no_words_before_the_first_audio_tells_the_caller(tmp_path, monkeypatch):
    """The caller's voice (or noise) cuts the answer before any of it played, on an output that cannot pause: the library
    drops the reply with no line and no turn. The caller is told and the record says not_spoken."""
    monkeypatch.setattr(voice_session, "FakeTTS", SlowAnswerVoice)
    stt = [FakeUserSpeech(start_time=0.2, end_time=1.6, transcript=FIRST, stt_delay=STT_DELAY)]
    heard, records = run(tmp_path, stt=stt, vad=[Speech(FIRST, 0.2, 1.6), Speech("", 6.0, 6.6)], responses=[say(FIRST, ANSWER_A)])
    assert not heard_line(heard, "You must be 18 or over to apply.")
    assert heard_line(heard, ANSWER_LOST)
    assert [r["status"] for r in records] == ["not_spoken"]


def test_an_okay_while_the_answer_waits_tells_the_caller(tmp_path, monkeypatch):
    """A short "okay" while the written answer waits for its first audio: the turn is an acknowledgement, the answer is
    dropped. The caller hears that it was cut off; the record says not_spoken, not cited."""
    monkeypatch.setattr(voice_session, "FakeTTS", SlowAnswerVoice)
    stt = [FakeUserSpeech(start_time=0.2, end_time=1.6, transcript=FIRST, stt_delay=STT_DELAY),
           FakeUserSpeech(start_time=6.0, end_time=6.6, transcript="Okay.", stt_delay=STT_DELAY)]
    heard, records = run(tmp_path, stt=stt, vad=[Speech(FIRST, 0.2, 1.6), Speech("Okay.", 6.0, 6.6)], responses=[say(FIRST, ANSWER_A)],
                         can_pause=True)
    assert not heard_line(heard, "You must be 18 or over to apply.")
    assert heard_line(heard, ANSWER_LOST) and heard_line(heard, ACK_LINE)
    assert [r["status"] for r in records][:1] == ["not_spoken"]


def test_an_answer_heard_after_a_false_interruption_stays_cited(tmp_path, monkeypatch):
    """The room's output can pause: voice with no words pauses the answer and it resumes. Nothing extra is said."""
    monkeypatch.setattr(voice_session, "FakeTTS", SlowAnswerVoice)
    stt = [FakeUserSpeech(start_time=0.2, end_time=1.6, transcript=FIRST, stt_delay=STT_DELAY)]
    heard, records = run(tmp_path, stt=stt, vad=[Speech(FIRST, 0.2, 1.6), Speech("", 6.0, 6.6)], responses=[say(FIRST, ANSWER_A)],
                         can_pause=True)
    assert heard_line(heard, "You must be 18 or over to apply.") and not heard_line(heard, ANSWER_LOST)
    assert [r["status"] for r in records] == ["cited"]
