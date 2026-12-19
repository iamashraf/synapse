"""EarlyStart on the installed SDK's StreamAdapterWrapper, with a scripted VAD and a speech-to-text the test answers by
hand: no clock, no sleeps beyond yielding to the loop."""
import asyncio
import functools

import pytest
from livekit import rtc
from livekit.agents import stt
from livekit.agents.vad import VAD, VADCapabilities, VADEvent, VADEventType, VADStream

from synapse.workers import agent, early_stt
from synapse.workers.early_stt import MARGIN, EarlyStart

WINDOW = 0.032


def sync(fn):
    return functools.wraps(fn)(lambda *a, **kw: asyncio.run(fn(*a, **kw)))


def frame(samples: int = 512) -> rtc.AudioFrame:
    return rtc.AudioFrame(data=b"\x01\x00" * samples, sample_rate=16000, num_channels=1, samples_per_channel=samples)


class ScriptedVAD(VAD):
    """Each stream emits the events the test puts on `events`; None ends the stream."""
    def __init__(self):
        super().__init__(capabilities=VADCapabilities(update_interval=WINDOW))
        self.events: asyncio.Queue = asyncio.Queue()

    def stream(self):
        return _Scripted(self)


class _Scripted(VADStream):
    async def _main_task(self):
        while (ev := await self._vad.events.get()) is not None:
            self._event_ch.send_nowait(ev)


class HandSTT(stt.STT):
    """recognize() waits until the test answers it. `asked` holds the sample count of each request, in order."""
    def __init__(self):
        super().__init__(capabilities=stt.STTCapabilities(streaming=False, interim_results=False))
        self.asked: list[int] = []
        self.answers: list[asyncio.Future] = []
        self.cancelled = 0

    async def _recognize_impl(self, buffer, *, language, conn_options):
        self.asked.append(buffer.samples_per_channel)
        fut = asyncio.get_running_loop().create_future()
        self.answers.append(fut)
        try:
            text = await fut
        except asyncio.CancelledError:
            self.cancelled += 1
            raise
        return stt.SpeechEvent(type=stt.SpeechEventType.FINAL_TRANSCRIPT, alternatives=[stt.SpeechData(language="en", text=text)])


def start():
    return VADEvent(type=VADEventType.START_OF_SPEECH, samples_index=0, timestamp=0, speech_duration=0, silence_duration=0,
                    frames=[frame(8000)], speaking=True)


def window(silence: float):
    return VADEvent(type=VADEventType.INFERENCE_DONE, samples_index=0, timestamp=0, speech_duration=0, silence_duration=0,
                    frames=[frame()], speaking=True, raw_accumulated_silence=silence)


def end(samples: int):
    return VADEvent(type=VADEventType.END_OF_SPEECH, samples_index=0, timestamp=0, speech_duration=1.0, silence_duration=0.4,
                    frames=[frame(samples)], speaking=False)


async def settle():
    for _ in range(20):
        await asyncio.sleep(0)


class Run:
    def __init__(self):
        self.vad, self.stt = ScriptedVAD(), HandSTT()
        self.stream = EarlyStart(stt=self.stt, vad=self.vad).stream()
        self.out: list[stt.SpeechEvent] = []
        self.reader = asyncio.create_task(self._read())

    async def _read(self):
        async for ev in self.stream:
            self.out.append(ev)

    async def send(self, *events):
        for ev in events:
            self.vad.events.put_nowait(ev)
        await settle()

    def kinds(self):
        return [ev.type.value for ev in self.out]

    async def close(self):
        self.vad.events.put_nowait(None)
        self.stream.end_input()
        await asyncio.wait_for(self.reader, 5)
        await self.stream.aclose()


@sync
async def test_a_pause_that_ends_the_utterance_is_transcribed_once_and_before_the_end_of_speech():
    r = Run()
    await r.send(start(), window(0.0), window(MARGIN - WINDOW))
    assert r.stt.asked == []  # not yet MARGIN of silence
    await r.send(window(MARGIN))
    assert r.stt.asked == [8000 + 3 * 512]  # everything heard so far, the padding before the speech included
    r.stt.answers[0].set_result("my card is lost")
    await r.send(window(MARGIN + WINDOW))
    assert r.kinds() == ["start_of_speech"]  # the answer is held: no transcript before the VAD's end of speech
    await r.send(end(20000))
    assert r.stt.asked == [8000 + 3 * 512]  # no second request
    assert r.kinds() == ["start_of_speech", "end_of_speech", "final_transcript"]
    assert r.out[-1].alternatives[0].text == "my card is lost"
    await r.close()


@sync
async def test_the_end_of_speech_waits_for_an_early_request_still_under_way():
    r = Run()
    await r.send(start(), window(MARGIN), end(20000))
    assert len(r.stt.asked) == 1 and r.kinds() == ["start_of_speech", "end_of_speech"]
    r.stt.answers[0].set_result("yes")
    await settle()
    assert r.kinds()[-1] == "final_transcript" and r.out[-1].alternatives[0].text == "yes"
    await r.close()


@sync
async def test_a_caller_who_goes_on_gets_the_whole_utterance_transcribed_and_one_early_request_at_most():
    r = Run()
    await r.send(start(), window(MARGIN))
    assert len(r.stt.asked) == 1
    await r.send(window(0.0))  # speech again
    assert r.stt.cancelled == 1
    await r.send(window(MARGIN), window(MARGIN + WINDOW))  # a second pause: no second early request
    assert len(r.stt.asked) == 1
    await r.send(end(40000))
    assert r.stt.asked == [8000 + 512, 40000]  # the VAD's own buffer, as the library sends it
    r.stt.answers[1].set_result("four four two, sorry, four four four two")
    await settle()
    assert r.kinds() == ["start_of_speech", "end_of_speech", "final_transcript"]
    assert r.out[-1].alternatives[0].text == "four four two, sorry, four four four two"
    await r.close()


@sync
async def test_the_next_utterance_may_be_asked_early_again_and_an_empty_answer_gives_no_transcript():
    r = Run()
    await r.send(start(), window(MARGIN), window(0.0), end(20000))
    r.stt.answers[1].set_result("")
    await r.send(start(), window(MARGIN))
    assert len(r.stt.asked) == 3
    r.stt.answers[2].set_result("no")
    await r.send(end(20000))
    assert r.kinds() == ["start_of_speech", "end_of_speech", "start_of_speech", "end_of_speech", "final_transcript"]
    await r.close()


@sync
async def test_an_utterance_with_no_pause_or_a_long_one_is_sent_only_at_the_end_of_speech(monkeypatch):
    r = Run()
    await r.send(start(), window(0.0), end(20000))
    assert r.stt.asked == [20000]
    r.stt.answers[0].set_result("hello")
    monkeypatch.setattr(early_stt, "MAX_EARLY_AUDIO", 0.5)  # the start frame alone is 0.5 s
    await r.send(start(), window(MARGIN), window(MARGIN + WINDOW))
    assert len(r.stt.asked) == 1
    await r.send(end(30000))
    assert r.stt.asked == [20000, 30000]
    r.stt.answers[1].set_result("a long one")
    await settle()
    await r.close()


@sync
async def test_closing_the_stream_cancels_an_early_request():
    r = Run()
    await r.send(start(), window(MARGIN))
    await r.close()
    assert r.stt.cancelled == 1


@sync
async def test_a_failed_early_request_fails_the_utterance_like_the_one_request_did():
    r = Run()
    await r.send(start(), window(MARGIN))
    r.stt.answers[0].set_exception(RuntimeError("down"))
    await r.send(end(20000))
    assert len(r.stt.asked) == 1  # not asked again: the library's own retries were inside that request
    with pytest.raises(Exception):
        await asyncio.wait_for(r.reader, 5)
    await r.stream.aclose()


def test_the_session_gets_the_early_adapter_only_with_the_flag_and_a_vad(monkeypatch):
    monkeypatch.setenv("STT_URL", "http://127.0.0.1:1/v1")
    async def build(with_vad):
        return agent.speech_to_text(ScriptedVAD() if with_vad else None)
    monkeypatch.delenv("SPEECH_EARLY_STT", raising=False)
    assert not isinstance(asyncio.run(build(True)), EarlyStart)
    monkeypatch.setenv("SPEECH_EARLY_STT", "1")
    assert not isinstance(asyncio.run(build(False)), EarlyStart)  # a person's voice on the call keeps the library adapter
    made = asyncio.run(build(True))
    assert isinstance(made, EarlyStart) and made.capabilities.streaming and not made.capabilities.interim_results
    assert made.model == agent.stt_model() and made.wrapped_stt.capabilities.streaming is False
