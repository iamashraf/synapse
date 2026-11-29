"""POST /api/studio/chat/transcribe: builder-chat voice input. Admin only (studio.chat), CSRF, 20 a minute per session.

The browser sends 16 kHz mono 16-bit PCM WAV (0.3 to 30 s) as base64 JSON. The console sends it to the local Whisper
(ADR 0009: no cloud speech) and answers the masked text. The text only fills the admin's message box: sending it is the normal
message route with its own checks. Audio stays in memory for this request. 30 s of WAV stays under the 1 MB upload spool in
mlx_audio, so Whisper does not spill it to a temp file either. Audit rows and logs never carry audio or text."""
import base64
import binascii
import json
import logging
import struct
import time
from dataclasses import dataclass

import httpx
from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field

from . import masking
from .auth import Subject, audit, require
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


@dataclass(frozen=True)
class TranscribeConfig:
    client: httpx.AsyncClient | None = None  # base URL is Whisper's /v1; None: not configured, the route answers 503
    model: str = STT_MODEL_DEFAULT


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
    limiter = RateLimit(time.time, limit=20)  # hands-free speech: one request per utterance; Whisper is shared with live calls

    @r.post(PATH)
    async def transcribe(body: AudioIn, request: Request, who: Subject = Depends(require("studio.chat"))):
        ctx = request.app.state.ctx
        audit(ctx, who.user.id, ACTION, PATH, "attempt", "ok")
        try:
            text = await _run(cfg, limiter, who, body.audio)
        except ApiError as e:
            audit(ctx, who.user.id, ACTION, PATH, "denied" if e.status == 429 else "error", str(e.status))
            raise
        audit(ctx, who.user.id, ACTION, PATH, "ok", "200")
        return {"text": text}

    return r


async def _run(cfg: TranscribeConfig, limiter: RateLimit, who: Subject, audio: str) -> str:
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
    try:
        res = await cfg.client.post("/audio/transcriptions", files={"file": ("audio.wav", wav, "audio/wav")},
                                    data={"model": cfg.model, "response_format": "json", "language": "en"})
        res.raise_for_status()
        text = res.json()["text"]
        if not isinstance(text, str):
            raise ValueError("text is not a string")
    except (httpx.HTTPError, ValueError, KeyError, TypeError) as e:
        log.error(json.dumps({"event": "transcribe_failed", "error_type": type(e).__name__}))
        raise ApiError(503, "dependency_down", "Voice input is not available right now.") from None
    return masking.mask_text(text.strip())[:MAX_TEXT]
