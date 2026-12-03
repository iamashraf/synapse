"""A short acknowledgement sound ("mm-hm", "uh-huh") said over the agent is not a turn; "stop" or a question still is.

The session tests run the production turn handling with a pausable output, as the room's is: the caller's voice pauses
the agent at once, and the final transcript decides whether that pause becomes an interruption."""
import asyncio
import functools
import json

import httpx
import virtual_clock
from openai import AsyncOpenAI
from voice_session import Speech, run_voice_session

from livekit.agents import Agent
from livekit.plugins import openai
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from synapse.tracing import MaskingExporter, use_moments
from synapse.workers.backchannel import is_backchannel
from synapse.workers.base import SynapseAgent

LINE = "Here is a long answer that the agent reads out for several seconds."


def sync(fn):
    @functools.wraps(fn)
    def wrapper():
        virtual_clock.run(fn())
    return wrapper


class Talker(Agent):
    """Says LINE (6 s of audio) on entry. Its speech-to-text node is the production one under test."""

    def __init__(self, filtered: bool = True) -> None:
        super().__init__(instructions="test")
        self._filtered = filtered

    async def on_enter(self) -> None:
        self.session.say(LINE)

    def stt_node(self, audio, model_settings):
        node = SynapseAgent.stt_node if self._filtered else Agent.stt_node
        return node(self, audio, model_settings)


async def over_line(text: str, *, filtered: bool = True, start: float = 2.0, then: str = ""):
    """`text` at `start` s into the 6 s line; `then` (optional) after the line has ended."""
    speeches = [Speech(text, start, start + 0.4)] + ([Speech(then, 12.0, 13.0)] if then else [])
    run = await run_voice_session(Talker(filtered), speeches, tts_seconds=6.0, can_pause=True, settle=9.0)
    assert not [line for line in run.logs if "Error in _stt_pump" in line]  # the speech-to-text stream stayed up
    return run


def items(run) -> list[dict]:
    return json.loads(run.history)["items"]


def asked(run) -> list[str]:
    """The caller lines the model was asked to answer."""
    return [m["content"][0] for m in items(run) if m.get("role") == "user"]


def interrupted(run) -> bool:
    return any(m.get("interrupted") for m in items(run) if m.get("role") == "assistant")


def timing(run) -> tuple:
    """How long the agent spoke before the caller stopped it, and the caller turn's transcription and end-of-turn delays."""
    said = next(m["metrics"] for m in items(run) if m.get("role") == "assistant")
    heard = next(m["metrics"] for m in items(run) if m.get("role") == "user")
    return (round(said["stopped_speaking_at"] - said["started_speaking_at"], 3),
            round(heard["transcription_delay"], 3), round(heard["end_of_turn_delay"], 3))


def test_vocabulary():
    for text in ["Mm-hmm.", "Mm-hm.", "mhm", "Uh-huh.", "uh huh", "Um-hum.", "Mm.", "Mmm.", "Hmm.", "Hm.",
                 "Mm-hmm, mm-hmm."]:
        assert is_backchannel(text), text
    for text in ["Yeah.", "Yep.", "Okay.", "Right.", "Sure.", "All right.", "Oh.", "I see.", "Got it.", "Yeah, yeah.",
                 "Stop.", "Wait.", "No.", "Yes.", "Hmm?", "Um.", "Mm-hmm, stop.", "", "mm mm mm mm",
                 "What's my balance?", "Mm-hmm, I lost my card."]:
        assert not is_backchannel(text), text


@sync
async def test_unfiltered_backchannel_takes_the_turn():
    """Control: without the filter the harness shows today's failure."""
    run = await over_line("Mm-hmm.", filtered=False)
    assert asked(run) == ["Mm-hmm."] and interrupted(run)


@sync
async def test_backchannel_over_the_agent_is_not_a_turn():
    mem = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(MaskingExporter(mem)))
    use_moments(provider)  # the worker's moment tracer (common.py), exported with the call's traces
    try:
        run = await over_line("Mm-hmm.", then="What's my balance?")
    finally:
        use_moments(None)
    assert [sp.name for sp in mem.get_finished_spans()] == ["turn.backchannel"]
    assert asked(run) == ["What's my balance?"] and len(run.llm.requests) == 1  # the next turn is alone and answered
    assert not interrupted(run)
    assert any("AgentFalseInterruptionEvent" in e and "resumed=True" in e for e in run.events)


@sync
async def test_stop_and_a_question_interrupt_as_before():
    for text in ["Stop.", "Wait, what's my balance?"]:
        before = await over_line(text, filtered=False)
        after = await over_line(text)
        assert asked(after) == [text] and interrupted(after), text
        assert timing(after) == timing(before), text  # the same moments on the simulated clock


@sync
async def test_yeah_after_the_agent_finished_is_a_turn():
    run = await over_line("Yeah.", start=8.0)
    assert asked(run) == ["Yeah."] and not interrupted(run)


def whisper(text: str, delay: float):
    """Production's path: the non-streaming openai.STT behind the StreamAdapter, its final `delay` s after the speech."""
    async def handler(request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(delay)
        return httpx.Response(200, json={"text": text})
    client = AsyncOpenAI(api_key="local", base_url="http://stt.invalid/v1",
                         http_client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    return openai.STT(client=client, model="m", language="en")


async def on_whisper(text: str, delay: float, filtered: bool = True):
    return await run_voice_session(Talker(filtered), [Speech(text, 2.0, 2.4)], stt=whisper(text, delay),
                                   tts_seconds=6.0, can_pause=True, settle=9.0)


@sync
async def test_the_non_streaming_path_holds_a_backchannel_and_passes_stop():
    for delay in (0.3, 2.5):  # a final before, and after, the 2 s false-interruption timer
        run = await on_whisper("Mm-hmm.", delay)
        assert asked(run) == [] and not interrupted(run), delay
        assert not [e for e in run.events if "user_transcription_timeout" in e], delay
        before, after = await on_whisper("Stop.", delay, filtered=False), await on_whisper("Stop.", delay)
        assert asked(after) == ["Stop."] and interrupted(after), delay
        assert timing(after) == timing(before), delay


@sync
async def test_yeah_over_the_agent_is_a_turn_as_today():
    """Sounds only: "yeah" mid-line, or over a question's last words, interrupts and reaches the model as before, so an
    answer is never swallowed. Both moments match the unfiltered run on the simulated clock."""
    for start in (2.0, 5.5):
        before, after = await over_line("Yeah.", filtered=False, start=start), await over_line("Yeah.", start=start)
        assert asked(after) == ["Yeah."] and interrupted(after), start
        assert timing(after) == timing(before), start
