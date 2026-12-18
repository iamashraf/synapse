"""Latency against concurrency of the two real speech servers on this machine, each alone: text to speech (MLX Kokoro,
/v1/audio/speech) and speech to text (Whisper, /v1/audio/transcriptions), both over mTLS with the agent client cert.
Shows where a server's latency bends when several calls speak at once. No stack, no model, no worker is involved.

Each level sends R rounds of C simultaneous requests with the same text or WAV, after one warm-up. Per level: time to
first byte (TTS) and total time as p50/p90/max, failures by kind, requests per second, and audio seconds per wall second.
The ramp stops when a level's p90 total passes 5x the single-request p90, or more than 20% of its requests fail.
Before each level `vm.swapusage` is read: above 4096 MB used, that level and all higher are skipped.
SYNAPSE_LOAD_SMOKE=1 runs concurrency 1 for one round, whatever the swap, to check the code. SYNAPSE_LOAD_CONC=1,2,4
sets the levels; SYNAPSE_PKI_DIR (default .pki) holds the certs. A port nobody listens on skips its test.
SYNAPSE_PERF_OUT=<file> writes the metrics as JSON:
  SYNAPSE_PERF_OUT=/tmp/s.json .venv/bin/python -m pytest -m timing tests/test_load_speech.py"""
import asyncio
import json
import os
import socket
import ssl
import time
import wave
from pathlib import Path

import httpx
import pytest
from test_load_calls import SWAP_MAX_MB, swap_used_mb
from test_turn_perf import summary

pytestmark = [pytest.mark.timing, pytest.mark.slow]

PKI = Path(os.environ.get("SYNAPSE_PKI_DIR", Path(__file__).resolve().parents[1] / ".pki")) / "live"
WAV = Path(os.environ.get("SYNAPSE_LOAD_WAV", Path(__file__).resolve().parents[1] / "synapse/workers/audio/tts_down.wav"))  # a spoken line
SMOKE = os.environ.get("SYNAPSE_LOAD_SMOKE") == "1"
LEVELS = [1] if SMOKE else [int(c) for c in os.environ.get("SYNAPSE_LOAD_CONC", "1,2,4,8,16").split(",")]
ROUNDS = 1 if SMOKE else 3
SLOWDOWN, FAIL_LIMIT = 5, 0.2
TEXT = "Your card is on its way, and it should reach you by Friday."
TTS_MODEL, STT_MODEL = "mlx-community/Kokoro-82M-bf16", "mlx-community/whisper-large-v3-turbo-asr-fp16"
PCM_BYTES_PER_S = 24000 * 2  # the live worker asks for "pcm" when it streams: 24 kHz, 16-bit mono
METRICS: dict = {"unit": "ms", "servers": {}}


@pytest.fixture(scope="module", autouse=True)
def _write_metrics():
    yield
    if out := os.environ.get("SYNAPSE_PERF_OUT"):
        with open(out, "w") as f:
            json.dump(METRICS, f, indent=1)


def client(server: str) -> httpx.AsyncClient:
    ctx = ssl.create_default_context(cafile=str(PKI / server / "ca.crt"))
    ctx.load_cert_chain(PKI / "agent-client/tls.crt", PKI / "agent-client/tls.key")
    return httpx.AsyncClient(verify=ctx, timeout=120)


async def tts_request(c: httpx.AsyncClient, url: str):
    t0 = time.perf_counter()
    body = {"model": TTS_MODEL, "voice": "af_heart", "input": TEXT, "response_format": "pcm"}
    async with c.stream("POST", f"{url}/v1/audio/speech", json=body) as r:
        r.raise_for_status()
        first, size = None, 0
        async for chunk in r.aiter_bytes():
            first = first or time.perf_counter() - t0
            size += len(chunk)
    if not size:
        raise ValueError("empty audio")
    return first, time.perf_counter() - t0, size / PCM_BYTES_PER_S


async def stt_request(c: httpx.AsyncClient, url: str):
    t0 = time.perf_counter()
    r = await c.post(f"{url}/v1/audio/transcriptions", data={"model": STT_MODEL}, files={"file": ("a.wav", WAV.read_bytes(), "audio/wav")})
    r.raise_for_status()
    if not r.json().get("text", "").strip():
        raise ValueError("empty transcript")
    total = time.perf_counter() - t0
    with wave.open(str(WAV)) as w:
        return total, total, w.getnframes() / w.getframerate()


async def level(c, url, request, conc: int) -> dict:
    ok, failures = [], {}
    t0 = time.perf_counter()
    for _ in range(ROUNDS):
        for res in await asyncio.gather(*(request(c, url) for _ in range(conc)), return_exceptions=True):
            if isinstance(res, BaseException):
                kind = type(res).__name__ if not isinstance(res, httpx.HTTPStatusError) else f"http_{res.response.status_code}"
                failures[kind] = failures.get(kind, 0) + 1
            else:
                ok.append(res)
    wall = time.perf_counter() - t0
    out = {"c": conc, "failures": failures, "req_per_s": round(len(ok) / wall, 2), "rtf": round(sum(r[2] for r in ok) / wall, 2)}
    if ok:
        out |= {"ttfb": summary([r[0] for r in ok]), "total": summary([r[1] for r in ok])}
    out["fail_rate"] = round(sum(failures.values()) / (conc * ROUNDS), 2)
    return out


def ramp(name: str, pki_dir: str, port: int, request, model: str) -> dict:
    try:
        socket.create_connection(("127.0.0.1", port), timeout=1).close()
    except OSError:
        pytest.skip(f"nothing listens on 127.0.0.1:{port}")
    url = f"https://127.0.0.1:{port}"
    out = METRICS["servers"][name] = {"url": url, "model": model, "levels": {}}
    stop = ""

    async def run():
        nonlocal stop
        base = None
        async with client(pki_dir) as c:
            warm = False
            for conc in LEVELS:
                swap = swap_used_mb()
                if not stop and not SMOKE and swap > SWAP_MAX_MB:
                    stop = f"swap {swap:.0f} MB used > {SWAP_MAX_MB}"
                if stop:
                    out["levels"][str(conc)] = {"skipped": stop}
                    continue
                if not warm:  # a level that is skipped for swap sends nothing, the warm-up included
                    warm = True
                    await request(c, url)
                r = out["levels"][str(conc)] = await level(c, url, request, conc) | {"swap_mb": swap}
                base = base or (r["total"]["p90_ms"] if "total" in r else None)
                if r["fail_rate"] > FAIL_LIMIT:
                    stop = f"failures {r['fail_rate']:.0%} at c={conc}"
                elif base and "total" in r and r["total"]["p90_ms"] > SLOWDOWN * base:
                    stop = f"p90 total {r['total']['p90_ms']} ms > {SLOWDOWN}x c={LEVELS[0]} p90 {base} ms"

    asyncio.run(run())
    return out


def check_smoke(out: dict):
    if SMOKE:
        r = out["levels"]["1"]
        assert r["failures"] == {} and r["total"]["n"] == 1, r


def test_tts_load():
    check_smoke(ramp("tts", "tts-server", 8713, tts_request, TTS_MODEL))


def test_stt_load():
    check_smoke(ramp("stt", "stt-server", 8711, stt_request, STT_MODEL))
