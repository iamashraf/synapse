"""When a service the call depends on fails: the fixed lines for a speech output or input outage, and the dependency
health that tells the worker server when to stop taking calls. The model path is in base.py (llm_node)."""
import json
import logging
import os
import threading
import time
import wave
from collections.abc import AsyncIterator, Callable, Mapping
from pathlib import Path

import httpx

from livekit import rtc
from synapse.tls.clients import sync_transport
from synapse.errlog import warn_limited
from synapse.workers.fixed_audio import VOICE
from synapse.workers.human import start_fault_handoff
from synapse.workers.lines import STT_DOWN_TEXT, TTS_DOWN_TEXT

log = logging.getLogger(__name__)

TTS_DOWN_WAV = Path(__file__).parent / "audio" / "tts_down.wav"  # recorded with the stack's own voice (scripts/record_tts_down.py)


def tts_down_wav(voice: str) -> Path:
    """The recorded line in the call's voice (scripts/record_tts_down.py): the female one keeps its first name."""
    return TTS_DOWN_WAV if voice == VOICE["voice"] else TTS_DOWN_WAV.with_name(f"tts_down_{voice}.wav")
FRAME_SECONDS = 0.02
REPEAT_SECONDS = 20.0  # the same fixed line is not spoken again within this long
PROBE_TIMEOUT = 2.0


def load_fixed_audio(path: Path) -> list[rtc.AudioFrame]:
    """A 16-bit mono PCM wav as 20 ms frames. FileNotFoundError when missing, ValueError for any other format."""
    try:
        w = wave.open(str(path), "rb")
    except (wave.Error, EOFError) as e:  # not a PCM wav at all
        raise ValueError("fixed audio is not a PCM wav") from e
    with w:
        if w.getsampwidth() != 2 or w.getnchannels() != 1:
            raise ValueError("fixed audio must be 16-bit mono PCM")
        rate = w.getframerate()
        per_frame = int(rate * FRAME_SECONDS)
        data = w.readframes(w.getnframes())
    size = per_frame * 2
    return [rtc.AudioFrame(data[i:i + size].ljust(size, b"\x00"), rate, 1, per_frame) for i in range(0, len(data), size)]


async def _play(frames: list[rtc.AudioFrame]) -> AsyncIterator[rtc.AudioFrame]:
    for f in frames:
        yield f


def install_fault_handlers(session, frames: list[rtc.AudioFrame], *, clock=time.monotonic) -> None:
    """On a non-recoverable speech output error play the recorded line (the voice is down, so it cannot be synthesised);
    on a speech input error say the fixed line through the voice. Each at most once per REPEAT_SECONDS. Either then hands
    the call to a person (human.start_fault_handoff, once per call). Model errors are handled in base.py. Nothing is
    logged but the line's name: never the error text."""
    last: dict[str, float] = {}
    call_id = getattr(getattr(session, "userdata", None), "call_id", None)

    @session.on("error")
    def _(ev):
        err = ev.error
        kind = getattr(err, "type", None)
        if getattr(err, "recoverable", True) or kind not in ("tts_error", "stt_error"):
            return
        name = "tts_down" if kind == "tts_error" else "stt_down"
        now = clock()
        if name in last and now - last[name] < REPEAT_SECONDS:
            return
        last[name] = now
        try:
            if name == "tts_down":
                session.say(TTS_DOWN_TEXT, audio=_play(frames), add_to_chat_ctx=False)
            else:
                session.say(STT_DOWN_TEXT)
            log.info(json.dumps({"event": "fixed_line", "name": name, "call_id": call_id}))
            # never an end (owner rule): a person takes the call. The voice cannot say a new line when it is the one down
            start_fault_handoff(session.userdata, session, said=name == "tts_down")
        except Exception as e:  # never let the handler break the call: the type only
            log.warning("call %s: fixed line %s failed: %s", call_id, name, type(e).__name__)


def _get(var: str, path: Callable[[str], str]) -> Callable[[], None]:
    def probe() -> None:
        base = os.environ.get(var, "")
        if not base:
            raise RuntimeError(f"{var} is not set")
        url = path(base.rstrip("/"))
        with httpx.Client(transport=sync_transport(url), timeout=PROBE_TIMEOUT) as c:  # None for plain http
            c.get(url).raise_for_status()
    return probe


def default_probes() -> dict[str, Callable[[], None]]:
    return {"stt": _get("STT_URL", lambda b: f"{b}/models"),
            "tts": _get("TTS_URL", lambda b: f"{b.removesuffix('/v1')}/healthz")}


class DependencyHealth:
    """Probes the services the worker depends on. A probe raises on failure. A dependency is down after `failures`
    probes in a row fail; the worker then reports full load and takes no new call until it answers again."""

    def __init__(self, probes: Mapping[str, Callable[[], None]], *, interval: float = 5.0, failures: int = 2):
        self.probes, self.interval, self.failures = probes, interval, failures
        self._misses = dict.fromkeys(probes, 0)

    def probe_once(self) -> None:
        for name, probe in self.probes.items():
            before = self.healthy
            try:
                probe()
                self._misses[name] = 0
            except Exception as e:
                self._misses[name] = self._misses.get(name, 0) + 1
                warn_limited(f"dependency probe {name}", e)
            if before != self.healthy:
                log.warning("dependency health: %s", "recovered" if self.healthy else f"{name} is down")

    @property
    def healthy(self) -> bool:
        return all(n < self.failures for n in self._misses.values())

    def load(self) -> float:
        return 0.0 if self.healthy else 1.0

    def start(self) -> None:
        def loop() -> None:
            while True:
                self.probe_once()
                time.sleep(self.interval)
        threading.Thread(target=loop, daemon=True, name="dependency-health").start()
