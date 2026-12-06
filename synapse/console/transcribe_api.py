"""POST /api/studio/chat/transcribe: builder-chat voice input. Admin only (studio.chat), CSRF, 20 a minute per session.

The browser sends 16 kHz mono 16-bit PCM WAV (0.3 to 30 s) as base64 JSON. The console sends it to the local Whisper
(no cloud speech) and answers the masked text. The text only fills the admin's message box: sending it is the normal
message route with its own checks. Audio stays in memory for this request. 30 s of WAV stays under the 1 MB upload spool in
mlx_audio, so Whisper does not spill it to a temp file either. Audit rows and logs never carry audio or text."""
import array
import asyncio
import base64
import binascii
import json
import logging
import re
import struct
import sys
import time
from dataclasses import dataclass

import httpx
from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field

from . import masking
from .auth import Subject, audit_off, require
from .errors import ApiError
from .throttle import RateLimit

log = logging.getLogger("synapse.console")
PATH = "/api/studio/chat/transcribe"
ACTION = "studio.chat.transcribe"
RATE, MIN_S, MAX_S = 16000, 0.3, 30.0
HEADER = 44
MAX_WAV = HEADER + int(MAX_S * RATE * 2)
MAX_B64 = (MAX_WAV + 2) // 3 * 4
MAX_BODY = MAX_B64 + 1024
MAX_TEXT = 2000  # the chat message limit
STT_MODEL_DEFAULT = "mlx-community/whisper-large-v3-turbo-asr-fp16"  # the agent worker's default (synapse.workers.agent)
FRAME, LOUD, MIN_VOICED = 480, 500, 10  # 30 ms frames; RMS 500 of 32768 is quiet speech; 10 loud frames = 0.3 s of speech
# what Whisper writes for silence or noise (its subtitle training data); dropped when it is the whole transcript
FILLER = frozenset({"you", "thank you", "thanks", "thank you very much", "thanks for watching", "thank you for watching", "bye",
                    "okay", "ok", "so", "uh", "um", "hmm", "please subscribe", "subtitles by the amara org community"})
GLOBAL_PER_MIN = 40  # across every admin: Whisper is shared with live calls
# One Whisper call, end to end. Measured live under host load: Whisper took up to 23 s when its paged-out model came back, and
# the TLS handshake through the 0.25-CPU stt-relay passed 2 s. The browser waits longer than this (VoiceControl), so it always
# gets the console's answer instead of giving up first while Whisper still works.
DEADLINE, CONNECT = 45.0, 10.0


def voiced(wav: bytes) -> int:
    """How many 30 ms frames are loud enough to be speech. Silence and hum never reach Whisper, where they turn into filler."""
    pcm = array.array("h", wav[HEADER:])
    if sys.byteorder != "little":
        pcm.byteswap()
    need = LOUD * LOUD * FRAME
    return sum(1 for i in range(0, len(pcm) - FRAME + 1, FRAME) if sum(x * x for x in pcm[i:i + FRAME]) >= need)


def filler(text: str) -> bool:
    """True for Whisper's no-speech output: a stock phrase, bracketed tags, punctuation only, or one phrase said over and over."""
    words = re.findall(r"[a-z0-9']+", re.sub(r"\[[^\]]*\]|\([^)]*\)", " ", text.lower()))
    if not words or " ".join(words) in FILLER:
        return True
    for n in range(1, 5):  # one to four words, four or more times, and nothing else
        if len(words) >= 4 * n and len(words) % n == 0 and words == words[:n] * (len(words) // n):
            return True
    return False


@dataclass(frozen=True)
class TranscribeConfig:
    client: httpx.AsyncClient | None = None  # base URL is Whisper's /v1; None: not configured, the route answers 503
    model: str = STT_MODEL_DEFAULT
    server_name: str | None = None  # TLS name to check when the URL names a relay (stt-relay forwards to Whisper, whose certificate says egress)
    deadline: float = DEADLINE


class AudioIn(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    audio: str = Field(max_length=MAX_B64)


def seconds(wav: bytes) -> float:
    """The length of a canonical 16 kHz mono PCM16 WAV; ValueError for anything else."""
    if len(wav) < HEADER or wav[:4] != b"RIFF" or wav[8:16] != b"WAVEfmt " or wav[36:40] != b"data":
        raise ValueError("not a wav")
    riff, fmt_size, fmt, channels, rate, byte_rate, block, bits = struct.unpack("<I4x4xIHHIIHH", wav[4:36])
    (size,) = struct.unpack("<I", wav[40:44])
    if (riff, fmt_size, fmt, channels, rate, byte_rate, block, bits) != (len(wav) - 8, 16, 1, 1, RATE, RATE * 2, 2, 16) or size != len(wav) - HEADER:
        raise ValueError("not 16 kHz mono pcm16")
    return size / (RATE * 2)


def build_router(cfg: TranscribeConfig) -> APIRouter:
    r = APIRouter()
    limiter = RateLimit(time.time, limit=20)  # hands-free speech: one request per utterance, per admin session
    shared = RateLimit(time.time, limit=GLOBAL_PER_MIN)
    busy = asyncio.Lock()

    @r.post(PATH)
    async def transcribe(body: AudioIn, request: Request, who: Subject = Depends(require("studio.chat"))):
        ctx = request.app.state.ctx
        await audit_off(ctx, who.user.id, ACTION, PATH, "attempt", "ok")
        try:
            text = await _run(cfg, limiter, shared, busy, who, body.audio)
        except ApiError as e:
            await audit_off(ctx, who.user.id, ACTION, PATH, "denied" if e.status == 429 else "error", str(e.status))
            raise
        await audit_off(ctx, who.user.id, ACTION, PATH, "ok", "200")
        return {"text": text}

    return r


async def _run(cfg: TranscribeConfig, limiter: RateLimit, shared: RateLimit, busy: asyncio.Lock, who: Subject, audio: str) -> str:
    if cfg.client is None:
        raise ApiError(503, "not_configured", "Voice input is not configured on this server.")
    if not limiter.allow(who.sid):
        raise ApiError(429, "rate_limited", "Too many recordings. Wait a minute and try again.")
    try:
        wav = base64.b64decode(audio, validate=True)
        length = seconds(wav)
    except (binascii.Error, ValueError):
        raise ApiError(400, "bad_request", "The recording could not be read.") from None
    if not MIN_S <= length <= MAX_S:
        raise ApiError(422, "invalid_request", "The recording must be 0.3 to 30 seconds long.")
    if await asyncio.to_thread(voiced, wav) < MIN_VOICED:  # up to ~0.1 s of pure Python: off the event loop
        return ""
    # Whisper is shared with live calls: at most one builder request is in it, and 40 a minute in all, so a caller's turn
    # waits behind at most one builder transcription. Busy is a 429; the browser says so and keeps listening.
    if busy.locked() or not shared.allow("all"):
        raise ApiError(429, "rate_limited", "Voice input is busy. Say it again in a moment.")
    async with busy:
        text = await _whisper(cfg, wav)
    return "" if filler(text) else masking.mask_text(text.strip())[:MAX_TEXT]


async def _whisper(cfg: TranscribeConfig, wav: bytes) -> str:
    start = time.monotonic()
    try:
        async with asyncio.timeout(cfg.deadline):
            # Connection: close, a new connection each time: Whisper drops an idle one after 5 s and the relay passes that on
            # late, so a reused one could be gone mid-request (RemoteProtocolError, seen live)
            res = await cfg.client.post("/audio/transcriptions", files={"file": ("audio.wav", wav, "audio/wav")},
                                        data={"model": cfg.model, "response_format": "json", "language": "en"},
                                        headers={"Connection": "close"},
                                        extensions={"sni_hostname": cfg.server_name} if cfg.server_name else None)
        res.raise_for_status()
        text = res.json()["text"]
        if not isinstance(text, str):
            raise ValueError("text is not a string")
    except (httpx.HTTPError, ValueError, KeyError, TypeError, TimeoutError) as e:
        log.error(json.dumps({"event": "transcribe_failed", "error_type": type(e).__name__, "ms": round((time.monotonic() - start) * 1000)}))
        raise ApiError(503, "dependency_down", "Voice input is not available right now.") from None
    return text
