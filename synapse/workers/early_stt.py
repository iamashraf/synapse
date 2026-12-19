"""The utterance goes to speech-to-text before the VAD reports the end of speech (SPEECH_EARLY_STT=1).

The library's StreamAdapter sends an utterance only at the VAD's end of speech, which comes VAD_MIN_SILENCE after the caller
stopped. EarlyStart sends the audio heard so far after MARGIN seconds of silence. If the caller says nothing more before the
end of speech, that answer is the final transcript; if they go on, it is dropped and the whole utterance is sent at the end
of speech, as before. Still one final transcript per utterance and no partial text, so no unmasked text leaves early.

Pattern: livekit-agents `stt/stream_adapter.py` (Apache-2.0), 1.8.11. `_run` is its `_run` plus the early request."""
import asyncio
import json
import logging
import time

from livekit.agents import stt, utils
from livekit.agents.stt.stream_adapter import StreamAdapterWrapper
from livekit.agents.types import DEFAULT_API_CONNECT_OPTIONS, NOT_GIVEN
from livekit.agents.vad import VADEventType

log = logging.getLogger("synapse.workers.early_stt")

MARGIN = 0.2  # seconds of silence before the early request; the lowest SPEECH_VAD_SILENCE, so that setting turns it off
MAX_EARLY_AUDIO = 30.0  # seconds; a longer utterance is sent once, at the end of speech


async def _drop(task: asyncio.Task) -> None:
    await utils.aio.cancel_and_wait(task)
    if not task.cancelled():
        task.exception()  # read, so a request that failed before the cancel is not reported as never retrieved


class EarlyStart(stt.StreamAdapter):
    def stream(self, *, language=NOT_GIVEN, conn_options=DEFAULT_API_CONNECT_OPTIONS):
        return _EarlyStream(self, vad=self._vad, wrapped_stt=self._stt, language=language, conn_options=conn_options)


class _EarlyStream(StreamAdapterWrapper):
    def _ask(self, frames):
        return self._wrapped_stt.recognize(buffer=utils.merge_frames(frames), language=self._language,
                                           conn_options=self._wrapped_stt_conn_options)

    async def _run(self) -> None:
        vad_stream = self._vad.stream()

        async def forward_input() -> None:
            async for item in self._input_ch:
                if isinstance(item, self._FlushSentinel):
                    vad_stream.flush()
                    continue
                vad_stream.push_frame(item)
            vad_stream.end_input()

        async def recognize() -> None:
            heard, seconds = [], 0.0
            early: asyncio.Task | None = None
            spent = False  # one early request per utterance: a caller who pauses often costs one extra request, not one per pause
            try:
                async for event in vad_stream:
                    if event.type == VADEventType.START_OF_SPEECH:
                        self._event_ch.send_nowait(stt.SpeechEvent(stt.SpeechEventType.START_OF_SPEECH))
                        heard, spent = list(event.frames), False
                        seconds = sum(f.duration for f in heard)
                    elif event.type == VADEventType.INFERENCE_DONE and event.speaking:
                        heard.extend(event.frames)
                        seconds += sum(f.duration for f in event.frames)
                        if early is not None and event.raw_accumulated_silence < MARGIN:  # the caller went on
                            await _drop(early)
                            early, spent = None, True
                            log.info(json.dumps({"event": "early_stt", "outcome": "dropped"}))
                        elif early is None and not spent and event.raw_accumulated_silence >= MARGIN and seconds <= MAX_EARLY_AUDIO:
                            early = asyncio.create_task(self._ask(heard))
                    elif event.type == VADEventType.END_OF_SPEECH:
                        speech_end_time = time.time() - event.silence_duration - event.inference_duration
                        self._event_ch.send_nowait(stt.SpeechEvent(type=stt.SpeechEventType.END_OF_SPEECH, speech_end_time=speech_end_time))
                        if early is not None:
                            task, early = early, None
                            answer = await task  # a failure is this utterance's failure, as the one request's was
                            log.info(json.dumps({"event": "early_stt", "outcome": "kept"}))
                        else:
                            answer = await self._ask(event.frames)
                        self._mark_provider_progress()
                        if not answer.alternatives or not answer.alternatives[0].text:
                            continue
                        self._event_ch.send_nowait(stt.SpeechEvent(
                            type=stt.SpeechEventType.FINAL_TRANSCRIPT, alternatives=[answer.alternatives[0]],
                            speech_end_time=speech_end_time if answer.speech_end_time is None else answer.speech_end_time))
            finally:
                if early is not None:
                    await _drop(early)

        tasks = [asyncio.create_task(forward_input(), name="forward_input"), asyncio.create_task(recognize(), name="recognize")]
        try:
            await asyncio.gather(*tasks)
        finally:
            await utils.aio.cancel_and_wait(*tasks)
            await vad_stream.aclose()
