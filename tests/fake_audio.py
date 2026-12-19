"""A fake voice and speaker for session tests that need speech to take time: a text-to-speech that makes silence of a
chosen length and an audio output that "plays" it in real time, so a test can see what happens while a line plays.

`harness(..., audio=True)` installs both. `Speaker.log` is the ordered list of events: ("first_frame", text),
("playout_end", text) for each synthesised piece, and `tts.requests` lists the text of every synthesis."""
from __future__ import annotations

import asyncio
import time

from livekit import rtc
from livekit.agents import tts
from livekit.agents.types import DEFAULT_API_CONNECT_OPTIONS
from livekit.agents.voice import io

RATE = 24000


class FakeTTS(tts.TTS):
    def __init__(self, seconds: float = 0.3, ttfb: float = 0.0) -> None:
        super().__init__(capabilities=tts.TTSCapabilities(streaming=False), sample_rate=RATE, num_channels=1)
        self.seconds = seconds
        self.ttfb = ttfb  # seconds before the audio, as a real voice's time to first byte
        self.requests: list[str] = []
        self.request_times: list[float] = []  # time.monotonic() of each synthesis request

    def synthesize(self, text, *, conn_options=DEFAULT_API_CONNECT_OPTIONS):
        self.requests.append(text)
        self.request_times.append(time.monotonic())
        return _Chunked(tts=self, input_text=text, conn_options=conn_options)

    def duration(self, text: str) -> float:
        """Seconds of audio for `text`; a subclass may vary it by text."""
        return self.seconds


class _Chunked(tts.ChunkedStream):
    async def _run(self, output_emitter: tts.AudioEmitter) -> None:
        if self._tts.ttfb:
            await asyncio.sleep(self._tts.ttfb)
        output_emitter.initialize(request_id="fake", sample_rate=RATE, num_channels=1, mime_type="audio/pcm")
        output_emitter.push(b"\x00\x00" * int(RATE * self._tts.duration(self.input_text)))
        output_emitter.flush()


class Speaker(io.AudioOutput):
    """Plays each segment for as long as its frames last. `log` holds ("first_frame", t) and ("playout_end", t) with
    t the time.monotonic() of the event."""

    def __init__(self) -> None:
        super().__init__(label="fake-speaker", capabilities=io.AudioOutputCapabilities(pause=False))
        self.log: list[tuple[str, float]] = []
        self._seconds = 0.0
        self._timer: asyncio.TimerHandle | None = None

    async def capture_frame(self, frame: rtc.AudioFrame) -> None:
        await super().capture_frame(frame)
        if self._seconds == 0.0:
            self.log.append(("first_frame", time.monotonic()))
            self.on_playback_started(created_at=time.time())
        self._seconds += frame.duration

    def flush(self) -> None:
        super().flush()
        seconds, self._seconds = self._seconds, 0.0
        self._timer = asyncio.get_running_loop().call_later(seconds, self._end, seconds, False)

    def clear_buffer(self) -> None:
        if self._timer is not None:
            self._timer.cancel()
        seconds, self._seconds = self._seconds, 0.0
        if self.captured_playout_segments and self._pending_playback_count:
            self._end(seconds, True)

    def _end(self, seconds: float, interrupted: bool) -> None:
        self.log.append(("playout_end", time.monotonic()))
        self.on_playback_finished(playback_position=seconds, interrupted=interrupted)
