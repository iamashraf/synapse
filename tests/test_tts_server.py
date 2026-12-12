import importlib.util
from pathlib import Path

import pytest

_spec = importlib.util.spec_from_file_location("tts_server", Path(__file__).parent.parent / "deploy" / "tts" / "server.py")
server = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(server)
parse_request = server.parse_request

VOICES = {"af_heart"}


def test_valid_request():
    assert parse_request(b'{"input":"hi","voice":"af_heart","response_format":"wav"}', VOICES) == ("hi", "af_heart", "wav", 1.0)


def test_defaults():
    assert parse_request(b'{"input":"hi"}', VOICES) == ("hi", "af_heart", "wav", 1.0)


@pytest.mark.parametrize("body", [b"", b"[]", b'{"input":""}', b'{"input":"x","voice":"nope"}',
    b'{"input":"x","speed":3}', b'{"input":"x","response_format":"mp3"}', b'{"input":"' + b"x" * 4097 + b'"}',
    b'{"input":"x","speed":true}', b'{"input":"' + b"x" * 65536 + b'"}'])
def test_bad_requests_rejected(body):
    with pytest.raises(ValueError):
        parse_request(body, VOICES)


@pytest.mark.parametrize("body", [b'{"input":"x","voice":["a"]}', b'{"input":"x","voice":{"a":1}}', b'{"input":["x"]}', b'{"input":5}'])
def test_non_string_fields_raise_value_error(body):
    with pytest.raises(ValueError):
        parse_request(body, VOICES)


# mutual TLS: a real ThreadingHTTPServer subclass on loopback, with a stub in place of the Kokoro model

import re
import socket
import threading
import time

import httpx
import numpy as np

from synapse.pki.spec import IDENTITIES
from synapse.pki.store import write_identity
from tests.tlsutil import NOW, make_pki, raw_ctx

SPEECH = b'{"input":"hello","voice":"af_heart","response_format":"wav"}'


class StubKokoro:
    def __init__(self):
        self.created = 0

    def get_voices(self):
        return ["af_heart"]

    def create(self, text, voice, speed, lang):
        self.created += 1
        return np.zeros(2400, dtype=np.float32), 24000


@pytest.fixture
def tts(tmp_path, monkeypatch):
    ca = make_pki(tmp_path, NOW)
    stub = StubKokoro()
    monkeypatch.setattr(server, "kokoro", stub)
    httpd = server.TlsServer(("127.0.0.1", 0), tmp_path / "live" / "tts-server", 0.2)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield type("Tts", (), {"port": httpd.server_address[1], "stub": stub, "live": tmp_path / "live", "ca": ca})
    httpd.shutdown()
    httpd.server_close()


def call(tts, client, method="POST", path="/v1/audio/speech", body=SPEECH):
    with httpx.Client(verify=raw_ctx(tts.live, client), timeout=10) as c:
        return c.request(method, f"https://127.0.0.1:{tts.port}{path}", content=body if method == "POST" else None,
                         extensions={"sni_hostname": "tts"})


def served_serial(tts):
    ctx = raw_ctx(tts.live, "agent-client")
    with socket.create_connection(("127.0.0.1", tts.port), timeout=5) as raw, ctx.wrap_socket(raw, server_hostname="tts") as s:
        return s.getpeercert()["serialNumber"]


@pytest.mark.parametrize("client", [None, "agent-otherca-client", "agent-expired-client", "tts-server"])
def test_tts_refuses_handshake_without_valid_cert(tts, client):
    with pytest.raises(httpx.TransportError):
        call(tts, client)
    assert tts.stub.created == 0


def test_tts_refuses_not_allowed_identity_before_body(tts):
    r = call(tts, "memory-client")  # a valid certificate, but only `agent` may synthesise
    assert r.status_code == 403 and tts.stub.created == 0


def test_tts_agent_identity_gets_audio(tts):
    r = call(tts, "agent-client")
    assert r.status_code == 200 and r.headers["content-type"] == "audio/wav" and r.content[:4] == b"RIFF"
    assert tts.stub.created == 1


def test_tts_health_is_open_to_any_ca_identity_and_unknown_routes_are_denied(tts):
    assert call(tts, "tts-client", "GET", "/healthz").status_code == 200
    assert call(tts, "ops-client", "GET", "/healthz").status_code == 200
    assert call(tts, "agent-client", "GET", "/v1/models").status_code == 200
    assert call(tts, "ops-client", "GET", "/v1/models").status_code == 403
    assert call(tts, "agent-client", "GET", "/nope").status_code == 403


def test_tts_plain_http_fails(tts):
    with pytest.raises(httpx.TransportError):
        httpx.get(f"http://127.0.0.1:{tts.port}/healthz", timeout=3)


def test_tts_swaps_context_on_renewal(tts):
    old = served_serial(tts)
    write_identity(tts.live, "tts-server", tts.ca.issue(IDENTITIES["tts"], "server", NOW))
    deadline = time.monotonic() + 5
    while served_serial(tts) == old:
        assert time.monotonic() < deadline, "the renewed certificate was never served"
        time.sleep(0.1)
    assert call(tts, "agent-client").status_code == 200


def test_tts_keeps_old_context_for_a_half_written_pair(tts):
    old = served_serial(tts)
    new = tts.ca.issue(IDENTITIES["tts"], "server", NOW)
    (tts.live / "tts-server" / "tls.crt").write_bytes(new.cert_pem)  # the key is still the old one
    time.sleep(0.8)
    assert served_serial(tts) == old and call(tts, "agent-client").status_code == 200


def test_tts_requires_tls_dir(monkeypatch, tmp_path):
    monkeypatch.delenv("TLS_SERVER_DIR", raising=False)
    with pytest.raises(SystemExit, match="TLS_SERVER_DIR is required"):
        server.main()
    with pytest.raises(ValueError, match="TLS folder .*absent"):
        server.TlsServer(("127.0.0.1", 0), tmp_path / "absent", 30)


# streamed PCM: one HTTP chunk per phoneme batch, behind TTS_STREAM

import asyncio

PCM = b'{"input":"hello","voice":"af_heart","response_format":"pcm"}'
BATCHES = [np.full(2400, v, dtype=np.float32) for v in (0.1, 0.2, 0.3)]


class StreamingKokoro(StubKokoro):
    def __init__(self, batches=BATCHES, fail_at=None):
        super().__init__()
        self.batches, self.fail_at, self.gate, self.yielded = batches, fail_at, None, 0

    def create(self, text, voice, speed, lang):
        return np.concatenate(self.batches), 24000

    async def create_stream(self, text, voice, speed, lang):
        for i, b in enumerate(self.batches):
            if i == self.fail_at:
                raise RuntimeError("secret text must not be logged")
            if i == 1 and self.gate is not None:
                await asyncio.to_thread(self.gate.wait, 10)
            self.yielded += 1
            yield b, 24000
            await asyncio.sleep(0.01)


@pytest.fixture
def streaming(tts, monkeypatch):
    tts.stub = StreamingKokoro()
    monkeypatch.setattr(server, "kokoro", tts.stub)
    monkeypatch.setattr(server, "STREAM", True)
    return tts


def raw_post(tts, body=PCM):
    ctx = raw_ctx(tts.live, "agent-client")
    raw = socket.create_connection(("127.0.0.1", tts.port), timeout=10)
    s = ctx.wrap_socket(raw, server_hostname="tts")
    s.sendall(b"POST /v1/audio/speech HTTP/1.1\r\nHost: tts\r\nContent-Length: %d\r\n\r\n" % len(body) + body)
    f = s.makefile("rb")
    head = []
    while (line := f.readline()) not in (b"\r\n", b""):
        head.append(line.decode().strip())
    return s, f, head


def next_chunk(f):
    size = int(f.readline(), 16)
    data = f.read(size)
    f.readline()
    return data


def test_stream_sends_one_chunk_per_batch_equal_to_the_whole_pcm(streaming):
    s, f, head = raw_post(streaming)
    assert head[0].endswith("200 OK") and "Transfer-Encoding: chunked" in head and "Content-Type: audio/pcm" in head
    chunks = []
    while chunk := next_chunk(f):
        chunks.append(chunk)
    assert chunks == [server.encode(b, 24000, "pcm")[0] for b in BATCHES]
    assert b"".join(chunks) == server.encode(np.concatenate(BATCHES), 24000, "pcm")[0]
    s.close()


def test_stream_first_chunk_arrives_before_the_second_batch_exists(streaming):
    streaming.stub.gate = threading.Event()
    s, f, _ = raw_post(streaming)
    assert len(next_chunk(f)) == 4800  # readable while the fake is still holding batch two
    assert streaming.stub.yielded == 1
    streaming.stub.gate.set()
    assert len(next_chunk(f)) == 4800
    s.close()


def test_stream_releases_the_lock_after_a_client_disconnect(streaming):
    streaming.stub.batches = BATCHES * 40
    s, f, _ = raw_post(streaming)
    next_chunk(f)
    f.close()
    s.close()
    deadline = time.monotonic() + 5
    while server.synth_lock.locked():
        assert time.monotonic() < deadline, "the lock was never released"
        time.sleep(0.05)
    assert streaming.stub.yielded < 120


def test_stream_failure_after_headers_ends_the_body_and_logs_only_the_type(streaming, caplog):
    streaming.stub.fail_at = 1
    s, f, head = raw_post(streaming)
    assert head[0].endswith("200 OK")
    assert len(next_chunk(f)) == 4800 and next_chunk(f) == b""  # terminal chunk
    assert "RuntimeError" in caplog.text and "secret" not in caplog.text
    s.close()


def test_stream_failure_before_the_first_batch_is_a_500(streaming):
    streaming.stub.fail_at = 0
    assert call(streaming, "agent-client", body=PCM).status_code == 500


def test_stream_switch_off_or_wav_keeps_content_length(streaming, monkeypatch):
    r = call(streaming, "agent-client", body=SPEECH)
    assert r.status_code == 200 and r.headers["content-length"] and "transfer-encoding" not in r.headers
    monkeypatch.setattr(server, "STREAM", False)
    r = call(streaming, "agent-client", body=PCM)
    assert r.headers["content-length"] == str(len(np.concatenate(BATCHES)) * 2)


def _load_server(monkeypatch, value):
    monkeypatch.delenv("TTS_STREAM", raising=False)
    value is None or monkeypatch.setenv("TTS_STREAM", value)
    spec = importlib.util.spec_from_file_location("tts_server_env", Path(__file__).parent.parent / "deploy" / "tts" / "server.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_the_stream_is_off_unless_tts_stream_is_exactly_1(monkeypatch):
    assert _load_server(monkeypatch, None).STREAM is False
    assert _load_server(monkeypatch, "").STREAM is False
    assert _load_server(monkeypatch, "0").STREAM is False
    assert _load_server(monkeypatch, "1").STREAM is True


def test_tts_logs_only_the_char_count(tts, caplog):
    caplog.set_level("INFO", logger="tts")
    assert call(tts, "agent-client", body=b'{"input":"secret words"}').status_code == 200
    assert [re.sub(r"\d+\.\d\d", "N", r.getMessage()) for r in caplog.records if r.name == "tts"] == ["speech chars=12 wait=N synth=N"]


def test_tts_logs_the_wait_for_the_lock_apart_from_the_synthesis(tts, caplog):
    """A slow first audio is either queueing behind another request on the one lock or a slow synthesis: the line says which."""
    caplog.set_level("INFO", logger="tts")
    server.synth_lock.acquire()
    threading.Timer(0.4, server.synth_lock.release).start()  # another request holds the lock for 0.4 s
    assert call(tts, "agent-client", body=b'{"input":"secret words"}').status_code == 200
    m = re.fullmatch(r"speech chars=12 wait=(\d+\.\d\d) synth=(\d+\.\d\d)", [r.getMessage() for r in caplog.records if r.name == "tts"][0])
    assert float(m.group(1)) >= 0.35  # no bound on synth: the host may be loaded


def test_tts_dockerfile_copies_every_synapse_module_the_server_imports():
    import ast
    root = Path(__file__).parent.parent
    copied = {w for line in (root / "deploy/tts/Dockerfile").read_text().splitlines() if line.startswith("COPY synapse/")
              for w in line.split()[1:-1]}
    todo, seen = [root / "deploy/tts/server.py"], set()
    while todo:
        path = todo.pop()
        for n in ast.walk(ast.parse(path.read_text())):
            mods = [n.module] if isinstance(n, ast.ImportFrom) and n.module else [a.name for a in getattr(n, "names", [])] if isinstance(n, ast.Import) else []
            for m in mods:
                if m.startswith("synapse") and m not in seen:
                    seen.add(m)
                    f = root / (m.replace(".", "/") + ".py")
                    if f.exists():
                        assert f"{m.replace('.', '/')}.py" in copied, f"Dockerfile does not COPY {f.relative_to(root)}"
                        todo.append(f)


def fake_model_modules(monkeypatch, kokoro_cls):
    """Stand-ins for onnxruntime and kokoro_onnx, which load_model() imports."""
    import sys
    import types
    ort = types.ModuleType("onnxruntime")
    ort.SessionOptions = lambda: types.SimpleNamespace(add_session_config_entry=lambda *a: None)
    ort.InferenceSession = lambda *a, **k: None
    mod = types.ModuleType("kokoro_onnx")
    mod.Kokoro, mod.EspeakConfig = types.SimpleNamespace(from_session=kokoro_cls), lambda **k: None
    monkeypatch.setitem(sys.modules, "onnxruntime", ort)
    monkeypatch.setitem(sys.modules, "kokoro_onnx", mod)


@pytest.mark.parametrize("text,threads", [("100000 100000\n", 1), ("200000 100000\n", 2), ("150000 100000\n", 2),
                                          ("max 100000\n", 0), (None, 0)])
def test_threads_follow_the_cgroup_cpu_quota(tmp_path, text, threads):
    if text is not None:
        (tmp_path / "cpu.max").write_text(text)
    assert server.quota_threads(tmp_path / "cpu.max") == threads


def test_load_model_warms_the_model_before_it_is_published(monkeypatch):
    seen = []

    class Warm(StubKokoro):
        def __init__(self, *a, **k):
            super().__init__()

        def create(self, text, voice, speed, lang):
            seen.append(server.kokoro)  # nothing is published while the warm-up runs
            return super().create(text, voice, speed, lang)

    fake_model_modules(monkeypatch, Warm)
    monkeypatch.setattr(server, "kokoro", None)
    server.load_model()
    assert seen == [None] and server.kokoro.created == 1


def test_load_model_warm_up_failure_crashes_and_never_publishes(monkeypatch):
    class Broken(StubKokoro):
        def __init__(self, *a, **k):
            super().__init__()

        def create(self, text, voice, speed, lang):
            raise RuntimeError("warm-up failed")

    fake_model_modules(monkeypatch, Broken)
    monkeypatch.setattr(server, "kokoro", None)
    with pytest.raises(RuntimeError):
        server.load_model()
    assert server.kokoro is None  # /healthz stays 503


def test_a_live_request_is_served_before_the_remaining_warm_up_requests(monkeypatch):
    order, release, started = [], threading.Event(), threading.Event()

    def run(name, warm, hold=None):
        with server.synth_slot(warm):
            order.append(name)
            if hold:
                started.set()
                hold.wait(5)

    first = threading.Thread(target=run, args=("warm1", True, release))
    first.start()
    assert started.wait(5)  # warm1 holds the lock
    waiting = [threading.Thread(target=run, args=(n, True)) for n in ("warm2", "warm3")]
    for t in waiting:
        t.start()
    time.sleep(0.1)
    live = threading.Thread(target=run, args=("live", False))
    live.start()
    time.sleep(0.1)
    release.set()
    for t in [first, *waiting, live]:
        t.join(5)
    assert order[:2] == ["warm1", "live"] and sorted(order[2:]) == ["warm2", "warm3"]
    assert server._live == 0


@pytest.mark.parametrize("header,expected", [({"X-Synapse-Priority": "warm"}, True), ({}, False)])
def test_the_handler_reads_the_warm_header(tts, monkeypatch, header, expected):
    from contextlib import contextmanager
    seen = []

    @contextmanager
    def slot(warm):
        seen.append(warm)
        yield

    monkeypatch.setattr(server, "synth_slot", slot)
    with httpx.Client(verify=raw_ctx(tts.live, "agent-client"), timeout=10) as c:
        r = c.post(f"https://127.0.0.1:{tts.port}/v1/audio/speech", content=SPEECH, headers=header,
                   extensions={"sni_hostname": "tts"})
    assert r.status_code == 200 and seen == [expected]


def test_every_copy_source_in_the_tts_dockerfile_is_allowed_by_its_containerignore():
    root = Path(__file__).parent.parent
    lines = (root / "deploy/tts/Dockerfile.containerignore").read_text().splitlines()
    rules = [l for l in lines if l and not l.startswith("#")]
    assert rules[0] == "*" and all(r.startswith("!") for r in rules[1:])  # deny all, then exact allows
    allowed = {r[1:] for r in rules[1:]}
    copies = [l.split()[1:-1] for l in (root / "deploy/tts/Dockerfile").read_text().splitlines() if l.startswith("COPY ") and "--from=" not in l]
    missing = [s for c in copies for s in c if s not in allowed]
    assert copies and not missing, f"not in deploy/tts/Dockerfile.containerignore, so the build cannot see them: {missing}"


# HTTP/1.1 keep-alive: one connection carries every sentence of a turn

def _plain_conn(tts):
    import http.client
    ctx = raw_ctx(tts.live, "agent-client")
    ctx.check_hostname = False  # the certificate names "tts"; the test dials loopback
    return http.client.HTTPSConnection("127.0.0.1", tts.port, context=ctx, timeout=10)


def test_tts_serves_two_requests_on_one_connection(tts):
    conn = _plain_conn(tts)
    try:
        for _ in range(2):
            conn.request("POST", "/v1/audio/speech", body=SPEECH)
            r = conn.getresponse()
            assert r.status == 200 and r.read()[:4] == b"RIFF"
            assert conn.sock is not None  # http.client drops the socket when the server said it will close
        assert tts.stub.created == 2
    finally:
        conn.close()


def test_tts_closes_after_a_refusal_that_left_the_body_unread(tts):
    conn = _plain_conn(tts)
    try:
        conn.request("POST", "/v1/audio/speech", headers={"Content-Length": "abc"})
        r = conn.getresponse()
        assert r.status == 411 and r.getheader("Connection") == "close"
    finally:
        conn.close()


def test_tts_keeps_idle_connections_longer_than_the_clients_do(tts):
    from synapse.serving import CLIENT_KEEPALIVE_S
    assert server.Handler.timeout > CLIENT_KEEPALIVE_S
