"""Local Kokoro text-to-speech server speaking the OpenAI /v1/audio/speech shape. No outbound connections."""
import io
import json
import os
import threading
import wave
from collections.abc import Collection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import numpy as np

MODEL_DIR = os.environ.get("TTS_MODEL_DIR", "/models")
HOST, PORT = os.environ.get("TTS_HOST", "0.0.0.0"), int(os.environ.get("TTS_PORT", "8712"))
DEFAULT_VOICE = "af_heart"
MAX_CHARS, MAX_BODY = 4096, 65536
synth_lock = threading.Lock()  # one synthesis at a time: the phonemizer is not safe to run concurrently
kokoro = None  # set by load_model(); importing this module never loads it


def parse_request(body: bytes, voices: Collection[str]) -> tuple[str, str, str, float]:
    """Return (text, voice, format, speed) or raise ValueError."""
    if len(body) > MAX_BODY:
        raise ValueError("body too large")
    try:
        req = json.loads(body)
    except (ValueError, RecursionError):
        raise ValueError("body must be JSON") from None
    if not isinstance(req, dict):
        raise ValueError("body must be a JSON object")
    text = req.get("input")
    if not isinstance(text, str) or not 1 <= len(text.strip()) <= MAX_CHARS:
        raise ValueError("bad input")
    speed = req.get("speed", 1.0)
    if isinstance(speed, bool) or not isinstance(speed, (int, float)) or not 0.5 <= speed <= 2.0:
        raise ValueError("bad speed")
    voice = req.get("voice", DEFAULT_VOICE)
    if not isinstance(voice, str) or voice not in voices:
        raise ValueError("unknown voice")
    fmt = req.get("response_format", "wav")
    if fmt not in ("wav", "pcm"):
        raise ValueError("bad response_format")
    return text.strip(), voice, fmt, float(speed)


def encode(samples: np.ndarray, rate: int, fmt: str) -> tuple[bytes, str]:
    pcm = (np.clip(samples, -1, 1) * 32767).astype("<i2").tobytes()
    if fmt == "pcm":
        return pcm, "audio/pcm"
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm)
    return buf.getvalue(), "audio/wav"


class Handler(BaseHTTPRequestHandler):
    timeout = 30  # socket timeout: drops stalled clients

    def _send(self, status: int, body: bytes, ctype: str = "application/json") -> None:
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _error(self, status: int, message: str) -> None:
        self._send(status, json.dumps({"error": message}).encode())

    def do_GET(self) -> None:
        path = self.path.split("?", 1)[0]
        if path == "/healthz":
            ok = kokoro is not None
            self._send(200 if ok else 503, json.dumps({"status": "ok" if ok else "loading"}).encode())
        elif path == "/v1/models":
            self._send(200, json.dumps({"object": "list", "data": [{"id": "kokoro", "object": "model"}]}).encode())
        else:
            self._error(404, "not found")

    def do_POST(self) -> None:
        if self.path != "/v1/audio/speech":
            return self._error(404, "not found")
        if "Transfer-Encoding" in self.headers:
            return self._error(411, "content-length required")
        try:
            length = int(self.headers.get("Content-Length", ""))
        except ValueError:
            return self._error(411, "content-length required")
        if not 0 <= length <= MAX_BODY:
            self.close_connection = True  # the oversize body is never read
            return self._error(413, "body too large")
        try:
            text, voice, fmt, speed = parse_request(self.rfile.read(length), kokoro.get_voices() if kokoro else ())
        except ValueError:
            return self._error(400, "invalid request")
        if kokoro is None:
            return self._error(503, "model not loaded")
        try:
            with synth_lock:
                samples, rate = kokoro.create(text, voice=voice, speed=speed, lang="en-us")
            audio, ctype = encode(samples, rate, fmt)
        except Exception:
            return self._error(500, "synthesis failed")
        self._send(200, audio, ctype)

    def log_message(self, format: str, *args) -> None:
        pass


def load_model() -> None:
    global kokoro
    from kokoro_onnx import EspeakConfig, Kokoro
    kokoro = Kokoro(f"{MODEL_DIR}/kokoro-v1.0.onnx", f"{MODEL_DIR}/voices-v1.0.bin",
                    espeak_config=EspeakConfig(data_path=os.environ.get("ESPEAK_DATA_PATH")))


if __name__ == "__main__":
    load_model()
    ThreadingHTTPServer((HOST, PORT), Handler).serve_forever()
