"""Local Kokoro text-to-speech server speaking the OpenAI /v1/audio/speech shape. No outbound connections.

Served over mutual TLS: a client needs a certificate from the local CA, and its identity must be allowed for the route.
"""
import asyncio
import io
import json
import logging
import math
import os
import socket
import ssl
import threading
import time
import wave
from collections.abc import Collection
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import numpy as np

from synapse.tls.files import TlsFolder, server_context
from synapse.tls.identity import allowed, peer_identity
from synapse.tls.policies import TTS

MODEL_DIR = os.environ.get("TTS_MODEL_DIR", "/models")
HOST, PORT = os.environ.get("TTS_HOST", "0.0.0.0"), int(os.environ.get("TTS_PORT", "8712"))
DEFAULT_VOICE = "af_heart"
MAX_CHARS, MAX_BODY = 4096, 65536
synth_lock = threading.Lock()  # one synthesis at a time: the phonemizer is not safe to run concurrently
HANDSHAKE_TIMEOUT = 10.0
WARM_HEADER = ("X-Synapse-Priority", "warm")  # sent by the workers' fixed-line warm-up; such a request yields to live ones
_gate = threading.Condition()
_live = 0  # live requests waiting for or holding synth_lock
STREAM = os.environ.get("TTS_STREAM") == "1"  # PCM answers go out one phoneme batch at a time
kokoro = None  # set by load_model(); importing this module never loads it
log = logging.getLogger("tts")


@contextmanager
def synth_slot(warm: bool):
    """Hold synth_lock for one synthesis. A live request goes first: a warm-up request takes the lock only while no live
    one is waiting, so a call waits behind at most the one warm-up synthesis already running."""
    global _live
    if warm:
        while True:
            with _gate:
                _gate.wait_for(lambda: _live == 0)
            synth_lock.acquire()
            if _live == 0:  # re-checked under the lock: a live request may have arrived meanwhile
                break
            synth_lock.release()
    else:
        with _gate:
            _live += 1
        synth_lock.acquire()
    try:
        yield
    finally:
        synth_lock.release()
        if not warm:
            with _gate:
                _live -= 1
                _gate.notify_all()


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
    protocol_version = "HTTP/1.1"  # keep-alive: one TLS handshake per turn, not per sentence; every reply has a Content-Length or is chunked
    timeout = 125  # socket timeout: drops stalled clients, and idle kept connections after the clients' 120 s (SERVER_KEEPALIVE_S)

    def _send(self, status: int, body: bytes, ctype: str = "application/json") -> None:
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        if self.close_connection:
            self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(body)

    def _error(self, status: int, message: str) -> None:
        self._send(status, json.dumps({"error": message}).encode())

    def _refuse_unless_allowed(self, method: str, path: str) -> bool:
        """Deny by default, before any header or body is read. Returns True if the request was refused."""
        peer = peer_identity(self.request.getpeercert())
        if allowed(TTS, f"{method} {path}", peer):
            return False
        log.warning("refused %s %s %s", peer, method, path)
        self.close_connection = True
        self._error(403, "identity not allowed")
        return True

    def do_GET(self) -> None:
        path = self.path.split("?", 1)[0]
        if self._refuse_unless_allowed("GET", path):
            return
        if path == "/healthz":
            ok = kokoro is not None
            self._send(200 if ok else 503, json.dumps({"status": "ok" if ok else "loading"}).encode())
        elif path == "/v1/models":
            self._send(200, json.dumps({"object": "list", "data": [{"id": "kokoro", "object": "model"}]}).encode())
        else:
            self._error(404, "not found")

    def do_POST(self) -> None:
        if self._refuse_unless_allowed("POST", self.path.split("?", 1)[0]):
            return
        self.close_connection = True  # until the body is read: a refusal below leaves it on the wire
        if self.path != "/v1/audio/speech":
            return self._error(404, "not found")
        if "Transfer-Encoding" in self.headers:
            return self._error(411, "content-length required")
        try:
            length = int(self.headers.get("Content-Length", ""))
        except ValueError:
            return self._error(411, "content-length required")
        if not 0 <= length <= MAX_BODY:
            return self._error(413, "body too large")
        body = self.rfile.read(length)
        self.close_connection = False  # fully read: the connection can serve the next sentence
        try:
            text, voice, fmt, speed = parse_request(body, kokoro.get_voices() if kokoro else ())
        except ValueError:
            return self._error(400, "invalid request")
        if kokoro is None:
            return self._error(503, "model not loaded")
        warm = self.headers.get(WARM_HEADER[0]) == WARM_HEADER[1]
        if STREAM and fmt == "pcm":
            return self._stream(text, voice, speed, warm)
        asked = time.monotonic()
        try:
            with synth_slot(warm):
                got = time.monotonic()
                samples, rate = kokoro.create(text, voice=voice, speed=speed, lang="en-us")
            audio, ctype = encode(samples, rate, fmt)
        except Exception:
            return self._error(500, "synthesis failed")
        done = time.monotonic()  # wait: queued behind another request on the one lock; synth: Kokoro itself
        log.info("speech chars=%d wait=%.2f synth=%.2f", len(text), got - asked, done - got)
        self._send(200, audio, ctype)

    def _stream(self, text: str, voice: str, speed: float, warm: bool) -> None:
        """Chunked PCM, one HTTP chunk per batch, written as soon as the batch exists. The lock is held throughout."""
        sent = False

        def start() -> None:
            self.send_response(200)  # the connection closes after (close_connection below)
            self.send_header("Content-Type", "audio/pcm")
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()

        async def run() -> None:
            nonlocal sent
            async for samples, rate in kokoro.create_stream(text, voice=voice, speed=speed, lang="en-us"):
                audio, _ = encode(samples, rate, "pcm")
                if not sent:
                    start()
                    sent = True
                self.wfile.write(b"%x\r\n%b\r\n" % (len(audio), audio))

        self.close_connection = True
        log.info("speech chars=%d", len(text))
        try:
            with synth_slot(warm):
                asyncio.run(run())
        except Exception as e:
            if not sent:
                return self._error(500, "synthesis failed")
            if isinstance(e, OSError):  # the client went away: stop quietly
                return
            log.warning("tts stream failed: %s", type(e).__name__)
        try:
            if not sent:  # a stream that produced nothing
                start()
            self.wfile.write(b"0\r\n\r\n")
        except OSError:
            pass

    def log_message(self, format: str, *args) -> None:
        pass


def quota_threads(cpu_max: Path = Path("/sys/fs/cgroup/cpu.max")) -> int:
    """CPUs the cgroup quota allows, rounded up; 0 (the ONNX Runtime default) when there is no quota."""
    try:
        quota, period = cpu_max.read_text().split()
    except FileNotFoundError:
        return 0
    return 0 if quota == "max" else math.ceil(int(quota) / int(period))


def load_model() -> None:
    global kokoro
    import onnxruntime as ort
    from kokoro_onnx import EspeakConfig, Kokoro
    options = ort.SessionOptions()
    # ORT sizes its pool to the machine's CPUs, not the quota: the extra spinning threads get throttled every period
    options.intra_op_num_threads = quota_threads()
    options.add_session_config_entry("session.intra_op.allow_spinning", "0")
    session = ort.InferenceSession(f"{MODEL_DIR}/kokoro-v1.0.onnx", options, providers=["CPUExecutionProvider"])
    model = Kokoro.from_session(session, f"{MODEL_DIR}/voices-v1.0.bin",
                                espeak_config=EspeakConfig(data_path=os.environ.get("ESPEAK_DATA_PATH")))
    model.create("Hello.", voice=DEFAULT_VOICE, speed=1.0, lang="en-us")  # first-use set-up happens here, before /healthz says ok
    kokoro = model


class _Accepted:
    """A connection accepted with the TLS context that was current at that moment."""

    def __init__(self, sock: socket.socket, ctx: ssl.SSLContext) -> None:
        self.sock, self.ctx = sock, ctx


class TlsServer(ThreadingHTTPServer):
    """Wraps each connection in its handler thread, so a slow handshake never blocks accept. A reloader thread swaps in a
    new, validated context object when the certificate files change; it never changes a context a handshake may be using."""

    def __init__(self, address: tuple[str, int], tls_dir: Path, reload_seconds: float) -> None:
        self.tls_dir = Path(tls_dir)
        self.context = server_context(self.tls_dir, require_client_cert=True)  # a bad folder stops startup with ValueError
        self._stop = threading.Event()
        self._reloader = threading.Thread(target=self._reload_forever, args=(reload_seconds,), daemon=True)
        super().__init__(address, Handler)
        self._reloader.start()

    def _reload_forever(self, interval: float) -> None:
        folder = TlsFolder(self.tls_dir)
        loaded, refused = folder.fingerprint(), None
        while not self._stop.wait(interval):
            current = folder.fingerprint()
            if current in (loaded, refused):
                continue
            try:
                self.context = server_context(self.tls_dir, require_client_cert=True)
                loaded, refused = current, None
            except ValueError as e:
                refused = current
                log.warning("tls reload refused: %s", e)

    def get_request(self):
        sock, address = super().get_request()
        return _Accepted(sock, self.context), address

    def process_request_thread(self, request: _Accepted, client_address) -> None:
        try:
            request.sock.settimeout(HANDSHAKE_TIMEOUT)
            tls_sock = request.ctx.wrap_socket(request.sock, server_side=True)
        except (ssl.SSLError, OSError):
            self.shutdown_request(request.sock)  # no certificate, a foreign one, or a plain-HTTP client
            return
        super().process_request_thread(tls_sock, client_address)

    def server_close(self) -> None:
        self._stop.set()
        super().server_close()


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    tls_dir = os.environ.get("TLS_SERVER_DIR")
    if not tls_dir:
        raise SystemExit("TLS_SERVER_DIR is required")
    server = TlsServer((HOST, PORT), Path(tls_dir), float(os.environ.get("TLS_RELOAD_SECONDS", "30")))  # fails fast on a bad TLS folder
    load_model()
    server.serve_forever()


if __name__ == "__main__":
    main()
