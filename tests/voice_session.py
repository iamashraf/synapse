"""Spoken session tests: a real AgentSession with a scripted caller (fake VAD, fake speech-to-text, fake audio input),
the production turn handling, a scripted chat model, and a record of every channel a secret could leak through.

Simulated time: run the test with `virtual_clock.run` (tests/virtual_clock.py). The fake VAD and speech-to-text read
`time.perf_counter` and the session reads `time.time`; both follow the loop's clock, so every delay keeps its length but
costs no wall time, and a loaded machine cannot reorder them. `run_voice_session` returns a VoiceRun;
`VoiceRun.blobs()` feeds `synapse.demo_secrets.scan`."""
from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass, field

import numpy as np
import virtual_clock
from fake_audio import FakeTTS
from fake_io import FakeAudioInput, FakeAudioOutput, FakeTextOutput
from fake_llm import FakeLLM
from fake_stt import FakeSTT, FakeUserSpeech
from fake_vad import FakeVAD
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from livekit import rtc
from livekit.agents import Agent, AgentSession
from livekit.agents.telemetry import set_tracer_provider
from livekit.agents.telemetry import tracer as lk_tracer
from livekit.agents.voice.events import EventTypes
from synapse.workers.agent import turn_handling

EVENTS: list[EventTypes] = ["user_state_changed", "agent_state_changed", "user_input_transcribed",
                            "user_transcription_timeout", "conversation_item_added", "agent_false_interruption",
                            "overlapping_speech", "function_tools_executed", "metrics_collected",
                            "session_usage_updated", "speech_created", "tool_execution_updated", "error", "close"]
STT_DELAY = 0.2  # seconds from the end of the speech to its final transcript
TICK = 0.1  # seconds of audio per pushed frame
_STANDARD = set(logging.LogRecord("", 0, "", 0, "", (), None).__dict__) | {"message", "asctime", "taskName"}


@dataclass
class Speech:
    transcript: str
    start: float
    end: float
    audio: np.ndarray | None = None  # int16 mono; None is silence
    sample_rate: int = 24000


@dataclass
class VoiceRun:
    said: list[str] = field(default_factory=list)  # every text sent to speech synthesis
    events: list[str] = field(default_factory=list)  # repr of every session event
    history: str = ""  # session.history as JSON
    requests: list[str] = field(default_factory=list)  # each model request, serialised with its tool names
    spans: list[str] = field(default_factory=list)  # every finished span, name and attributes
    logs: list[str] = field(default_factory=list)  # every log record at DEBUG, with its extra fields
    transcription: list[str] = field(default_factory=list)  # what reached the session's transcription output
    llm: FakeLLM | None = None
    session: AgentSession | None = None

    def blobs(self) -> dict[str, str]:
        return {"said": "\n".join(self.said), "events": "\n".join(self.events), "history": self.history,
                "requests": "\n".join(self.requests), "spans": "\n".join(self.spans), "logs": "\n".join(self.logs),
                "transcription": "\n".join(self.transcription)}


class _Logs(logging.Handler):
    def __init__(self, sink: list[str]) -> None:
        super().__init__(logging.DEBUG)
        self.sink = sink

    def emit(self, record: logging.LogRecord) -> None:
        extra = {k: v for k, v in record.__dict__.items() if k not in _STANDARD}
        self.sink.append(f"{record.name} {record.getMessage()} {extra!r} {record.exc_text or ''}")


async def _feed(audio_input: FakeAudioInput, speeches: list[Speech], duration: float) -> None:
    """Push the caller's audio in real time: a frame every TICK seconds, the speech's samples in its window, else silence."""
    rate = next((s.sample_rate for s in speeches if s.audio is not None), 16000)
    assert all(s.sample_rate == rate for s in speeches if s.audio is not None), "one sample rate per session"
    audio_input._sample_rate = rate
    per_tick = int(rate * TICK)
    loop = asyncio.get_running_loop()
    began = loop.time()
    for n in range(int(duration / TICK)):
        t = n * TICK
        samples = np.zeros(per_tick, dtype=np.int16)
        for s in speeches:
            if s.audio is not None and s.start <= t < s.end:
                clip = s.audio[int((t - s.start) * rate):][:per_tick]
                samples[:len(clip)] = clip
        audio_input.push(rtc.AudioFrame(data=samples.tobytes(), sample_rate=rate, num_channels=1,
                                        samples_per_channel=per_tick))
        await asyncio.sleep(max(0.0, began + (n + 1) * TICK - loop.time()))


async def run_voice_session(agent: Agent, speeches: list[Speech], *, llm: FakeLLM | None = None, userdata=None,
                            stt=None, settle: float = 2.0, tts_seconds: float = 0.05,
                            can_pause: bool = False, after_start=None) -> VoiceRun:
    """Start `agent` in a real AgentSession, play `speeches`, wait `settle` seconds after the last one, close.
    `stt` replaces the streaming FakeSTT (pass a non-streaming engine to test the StreamAdapter path).
    `tts_seconds` is the length of each synthesised line; `can_pause` gives the output the room's pause (talk-over tests).
    `after_start(session)` runs right after the session starts."""
    assert virtual_clock.is_virtual(), "run the test with virtual_clock.run: on the wall clock it is slow and races"
    run = VoiceRun(llm=llm or FakeLLM())
    fakes = [FakeUserSpeech(start_time=s.start, end_time=s.end, transcript=s.transcript, stt_delay=STT_DELAY)
             for s in speeches]
    session = AgentSession(
        vad=FakeVAD(fake_user_speeches=fakes),
        stt=stt or FakeSTT(fake_user_speeches=fakes),
        llm=run.llm,
        tts=(tts := FakeTTS(tts_seconds)),
        turn_handling=turn_handling(),  # the production values: a fake that skips them would prove nothing
        aec_warmup_duration=None,
        userdata=userdata,
    )
    run.session = session
    audio_input, text_output = FakeAudioInput(), FakeTextOutput()
    session.input.audio = audio_input
    session.output.audio = FakeAudioOutput(can_pause=can_pause)
    session.output.transcription = text_output
    for name in EVENTS:
        session.on(name, lambda ev: run.events.append(repr(ev)))

    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    set_tracer_provider(provider, allow_pii=True)
    root, handler = logging.getLogger(), _Logs(run.logs)
    old_level = root.level
    root.addHandler(handler)
    root.setLevel(logging.DEBUG)
    try:
        await session.start(agent)
        if after_start is not None:  # as the worker does right after start (live_transcript.install)
            after_start(session)
        duration = max([s.end for s in speeches], default=0.0) + settle
        await _feed(audio_input, speeches, duration)
        await session.aclose()
    finally:
        root.removeHandler(handler)
        root.setLevel(old_level)
        from opentelemetry import trace
        lk_tracer.set_provider(trace.NoOpTracerProvider())
    run.said = list(tts.requests)
    run.history = json.dumps(session.history.to_dict(), default=str)
    run.requests = [json.dumps({"ctx": ctx.to_dict(), "tools": tools}, default=str)
                    for ctx, tools in zip(run.llm.requests, run.llm.tools, strict=True)]
    run.spans = [f"{sp.name} {dict(sp.attributes or {})!r} {[(e.name, dict(e.attributes or {})) for e in sp.events]!r}"
                 for sp in exporter.get_finished_spans()]
    run.transcription = list(text_output._messages) + ([text_output._pushed_text] if text_output._pushed_text else [])
    return run
