"""A spoken secret is cut out of the speech-to-text stream before the session sees it.

Dates here are the fake demo dates in synapse/demo_secrets.py. Assertions are on booleans and on scan results, never
on the text, so a failure message cannot print a date."""
import contextlib
import functools

import httpx
import numpy as np
import pytest
import virtual_clock
from voice_session import Speech, run_voice_session

from livekit.agents import Agent, AgentTask, StopResponse, stt
from livekit.agents.llm import ToolError
from synapse.demo_secrets import DEMO_DOBS, dob_patterns, scan
from synapse.workers.secret import PLACEHOLDER, SecretHandlerError, divert_secret

SPOKEN = "March the fourteenth, nineteen eighty eight"
PATTERNS = dob_patterns(DEMO_DOBS["C1001"])
LATE = 3.0  # preemptive generation is off: the model is called only once endpointing commits the turn


def sync(fn):
    """No async test plugin here: run the coroutine test on its own event loop, on simulated time (tests/virtual_clock.py)."""
    @functools.wraps(fn)
    def wrapper():
        virtual_clock.run(fn())
    return wrapper


def ev(kind, text="", **kw):
    alts = [stt.SpeechData(language="en", text=text, confidence=0.9, words=None)] if text or kind in (
        stt.SpeechEventType.FINAL_TRANSCRIPT, stt.SpeechEventType.INTERIM_TRANSCRIPT,
        stt.SpeechEventType.PREFLIGHT_TRANSCRIPT) else []
    return stt.SpeechEvent(type=kind, alternatives=alts, **kw)


async def run_divert(events, handle):
    async def source():
        for e in events:
            yield e
    return [e async for e in divert_secret(source(), handle)]


T = stt.SpeechEventType


@sync
async def test_divert_drops_interim_and_preflight():
    out = await run_divert([ev(T.INTERIM_TRANSCRIPT, "march"), ev(T.PREFLIGHT_TRANSCRIPT, "march 14"),
                            ev(T.FINAL_TRANSCRIPT, "march 14 1988")], lambda t: None)
    assert [e.type for e in out] == [T.FINAL_TRANSCRIPT]


@sync
async def test_divert_replaces_final_text_and_calls_handle_once():
    got = []
    final = stt.SpeechEvent(type=T.FINAL_TRANSCRIPT, request_id="r1", alternatives=[
        stt.SpeechData(language="en", text=SPOKEN, confidence=0.8, start_time=1.0, end_time=2.0,
                       words=[])])
    out = await run_divert([final], got.append)
    assert got == [SPOKEN]  # positive control: the handler really got the speech
    assert len(out) == 1 and out[0].request_id == "r1"
    assert len(out[0].alternatives) == 1
    data = out[0].alternatives[0]
    assert data.text == PLACEHOLDER
    assert (data.confidence, data.language, data.start_time, data.end_time) == (0.8, "en", 1.0, 2.0)
    assert data.words is None


@sync
async def test_divert_passes_other_events():
    events = [ev(T.START_OF_SPEECH), ev(T.END_OF_SPEECH), stt.SpeechEvent(type=T.RECOGNITION_USAGE)]
    out = await run_divert(events, lambda t: pytest.fail("no handler call"))
    assert [e.type for e in out] == [e.type for e in events]
    assert all(a is b for a, b in zip(out, events))


@sync
async def test_divert_ignores_a_final_with_no_text():
    out = await run_divert([ev(T.FINAL_TRANSCRIPT, "")], lambda t: pytest.fail("no handler call"))
    assert [e.type for e in out] == [T.FINAL_TRANSCRIPT]


@sync
async def test_handler_failure_does_not_carry_text():
    def boom(text):
        raise ValueError(text)
    with pytest.raises(SecretHandlerError) as info:
        await run_divert([ev(T.FINAL_TRANSCRIPT, SPOKEN)], boom)
    e = info.value
    assert str(e) == "" and e.args == () and e.__cause__ is None and e.__suppress_context__ is True


class DobTask(AgentTask[None]):
    """What the verification step will be: speech goes to a handler, the model hears a placeholder."""

    def __init__(self, **kw):
        # The spike's findings (decision 0064-stt-node-diversion): preemptive generation off, or the placeholder
        # turn is sent to the model before the hook can stop it; turn detection "vad", because the text-based
        # detector finds "[date of birth]" unfinished and waits the full max_delay (2.5 s).
        super().__init__(instructions="Take a date of birth. No model reply.", tools=[], llm=None,
                         turn_handling={"turn_detection": "vad", "preemptive_generation": {"enabled": False}}, **kw)
        self.taken: list[str] = []
        self.turns = 0
        self.frames = 0

    def _take(self, text: str) -> None:
        self.taken.append(text)

    def stt_node(self, audio, model_settings):
        async def counted():
            async for f in audio:
                self.frames += f.samples_per_channel
                yield f
        return divert_secret(Agent.default.stt_node(self, counted(), model_settings), self._take)

    async def on_user_turn_completed(self, chat_ctx, new_message):
        self.turns += 1
        raise StopResponse()


class Host(Agent):
    def __init__(self, task):
        super().__init__(instructions="host")
        self.task = task

    async def on_enter(self):
        with contextlib.suppress(ToolError):  # the session closes with the task still open
            await self.task


def leaked(run) -> dict:
    return scan(run.blobs(), PATTERNS)


@sync
async def test_bare_speech_reaches_the_model_without_diversion():
    """The control for everything below: with no diversion the same speech is a user message to the model."""
    run = await run_voice_session(Agent(instructions="plain"), [Speech(SPOKEN, 0.2, 0.8)], settle=LATE)
    assert leaked(run) != {}
    assert any(p.search(r) for r in run.requests for p in PATTERNS)


@sync
async def test_secret_never_in_session_channels():
    task = DobTask()
    run = await run_voice_session(Host(task), [Speech(SPOKEN, 0.2, 0.8)], settle=1.5)  # the turn commits inside it
    assert task.taken == [SPOKEN]  # positive control
    assert leaked(run) == {}  # events, history, requests, spans, logs, transcription
    # the placeholder turn was committed and stopped by the hook, within 1.5 s: no model call, and the session heard
    # only the placeholder
    assert task.turns == 1 and PLACEHOLDER in run.blobs()["events"] and run.requests == []


def non_streaming_stt(text):
    from livekit.plugins import openai
    from openai import AsyncOpenAI

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"text": text})
    client = AsyncOpenAI(api_key="local", base_url="http://stt.invalid/v1",
                         http_client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    return openai.STT(client=client, model="m", language="en")


@sync
async def test_secret_never_leaks_through_the_non_streaming_stt_path():
    # production's openai.STT is not streaming: the default stt_node wraps it in a StreamAdapter (voice/agent.py:525-533)
    engine = non_streaming_stt(SPOKEN)
    assert not engine.capabilities.streaming
    task = DobTask()
    run = await run_voice_session(Host(task), [Speech(SPOKEN, 0.2, 0.8)], stt=engine, settle=1.5)
    assert task.taken == [SPOKEN]
    assert leaked(run) == {}
    assert task.turns == 1 and PLACEHOLDER in run.blobs()["events"] and run.requests == []


def test_scan_detects_a_planted_leak():
    assert scan({"x": "born 1988-03-14"}, PATTERNS) == {"x": [i for i, p in enumerate(PATTERNS)
                                                              if p.search("born 1988-03-14")]}
    assert scan({"x": "nothing here"}, PATTERNS) == {}
    assert scan({"b": b"born 1988-03-14"}, PATTERNS) != {}


def test_strict_patterns_ignore_bare_numbers():
    strict = dob_patterns(DEMO_DOBS["C1001"], strict=True)
    assert scan({"x": '{"tokens": 1988, "ms": 14}'}, strict) == {}
    assert scan({"x": '{"tokens": 1988, "ms": 14}'}, PATTERNS) != {}
    for form in ("1988-03-14", "03/14/1988", "14/03/1988", "March 14, 1988", "14 March 1988", "March fourteenth",
                 "fourteenth of March", "nineteen eighty eight", "nineteen eighty-eight"):
        assert scan({"x": f"said {form}."}, strict) != {}, "a strict pattern missed one of its own forms"


@sync
async def test_speech_audio_reaches_the_agent():
    task = DobTask()
    clip = (np.ones(24000 // 2, dtype=np.int16) * 100)
    await run_voice_session(Host(task), [Speech(SPOKEN, 0.2, 0.8, audio=clip)])
    assert task.frames >= clip.size


@sync
async def test_ready_made_dob_task_sends_value_to_model():
    """Documents why GetDOBTask is not used: the date is an ordinary user message to the model."""
    from livekit.agents.beta.workflows import GetDOBTask

    class AskHost(Agent):
        def __init__(self):
            super().__init__(instructions="host")

        async def on_enter(self):
            with contextlib.suppress(ToolError):
                await GetDOBTask()
    run = await run_voice_session(AskHost(), [Speech(SPOKEN, 0.2, 0.8)], settle=LATE)
    assert any(p.search(r) for r in run.requests for p in PATTERNS)
