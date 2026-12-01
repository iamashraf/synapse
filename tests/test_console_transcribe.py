"""POST /api/studio/chat/transcribe: builder-chat dictation through the local Whisper. The route only turns audio into text for the
admin's message box; sending stays the normal message route. A fake Whisper (httpx.MockTransport) stands in for mlx_audio."""
import asyncio
import base64
import json
import struct

import httpx
import pytest
from fastapi.testclient import TestClient

from console_fixtures import ORIGIN, PW, Clock, Rows
from synapse.console.app import create_app
from synapse.console.transcribe_api import TranscribeConfig

URL = "/api/studio/chat/transcribe"


def wav(seconds=1.0, rate=16000, channels=1, bits=16, fmt=1, loud=True):
    data = (b"\x40\x1f" if loud else b"\x01\x00") * int(seconds * rate * channels)  # 8000 is speech level, 1 is room silence
    block = channels * bits // 8
    head = b"RIFF" + struct.pack("<I", 36 + len(data)) + b"WAVE" + b"fmt " + struct.pack("<IHHIIHH", 16, fmt, channels, rate, rate * block, block, bits)
    return head + b"data" + struct.pack("<I", len(data)) + data


def b64(raw):
    return base64.b64encode(raw).decode()


class World:
    def __init__(self, tmp_path, answer=None, configured=True):
        self.seen = []

        def whisper(request):
            self.seen.append(request)
            return answer(request) if answer else httpx.Response(200, json={"text": "Add a guardrail for card numbers."})
        client = httpx.AsyncClient(base_url="http://stt:8711/v1", transport=httpx.MockTransport(whisper)) if configured else None
        self.audit = Rows()
        self.app = create_app(data_dir=tmp_path / "console", clock=Clock(), audit=self.audit,
                              transcribe=TranscribeConfig(client, model="whisper-test"))
        for name, role in (("alice", "admin"), ("sam", "supervisor"), ("ann", "agent")):
            self.app.state.ctx.users.add_user(name, PW, role)

    def login(self, name="alice"):
        c = TestClient(self.app, base_url=ORIGIN, headers={"Origin": ORIGIN}, raise_server_exceptions=False)
        assert c.post("/api/login", json={"username": name, "password": PW}).status_code == 204
        c.h = {"X-CSRF-Token": c.get("/api/me").json()["csrf"]}
        return c

    def rows(self):
        return [(r["outcome"], r["reason"]) for r in self.audit.rows if r["action"] == "studio.chat.transcribe"]


@pytest.fixture
def world(tmp_path):
    return World(tmp_path)


def test_admin_gets_the_local_whisper_text_and_nothing_is_sent_to_the_chat(world):
    c = world.login()
    r = c.post(URL, headers=c.h, json={"audio": b64(wav())})
    assert r.status_code == 200, r.text
    assert r.json() == {"text": "Add a guardrail for card numbers."}
    (req,) = world.seen
    assert req.url.path == "/v1/audio/transcriptions"
    body = req.content
    assert b'name="model"\r\n\r\nwhisper-test' in body and b'name="response_format"\r\n\r\njson' in body
    assert wav() in body  # the WAV goes as is, as the multipart file
    assert world.rows() == [("attempt", "ok"), ("ok", "200")]


def test_the_transcript_is_masked_and_never_audited(tmp_path):
    w = World(tmp_path, answer=lambda r: httpx.Response(200, json={"text": "my card is 4111 1111 1111 1111"}))
    c = w.login()
    text = c.post(URL, headers=c.h, json={"audio": b64(wav())}).json()["text"]
    assert "4111 1111 1111 1111" not in text
    assert "card" not in json.dumps(w.audit.rows)


def test_masking_leaves_an_ordinary_builder_request_alone(tmp_path):
    said = "create a policy that blocks refunds over 500"
    w = World(tmp_path, answer=lambda r: httpx.Response(200, json={"text": said}))
    c = w.login()
    assert c.post(URL, headers=c.h, json={"audio": b64(wav())}).json()["text"] == said


def test_the_transcript_is_cut_to_the_message_limit(tmp_path):
    w = World(tmp_path, answer=lambda r: httpx.Response(200, json={"text": "word " * 1000}))
    c = w.login()
    assert len(c.post(URL, headers=c.h, json={"audio": b64(wav())}).json()["text"]) <= 2000


@pytest.mark.parametrize("name", ["sam", "ann"])
def test_only_admins_may_dictate(world, name):
    c = world.login(name)
    assert c.post(URL, headers=c.h, json={"audio": b64(wav())}).status_code == 403
    assert world.seen == []


def test_csrf_and_session_are_required(world):
    c = world.login()
    assert c.post(URL, json={"audio": b64(wav())}).status_code == 403
    anon = TestClient(world.app, base_url=ORIGIN, headers={"Origin": ORIGIN})
    assert anon.post(URL, json={"audio": b64(wav())}).status_code == 401
    assert world.seen == []


def test_unconfigured_answers_503(tmp_path):
    w = World(tmp_path, configured=False)
    c = w.login()
    r = c.post(URL, headers=c.h, json={"audio": b64(wav())})
    assert (r.status_code, r.json()["error"]["code"]) == (503, "not_configured")


@pytest.mark.parametrize("audio", [
    "not base64!!",
    b64(b"RIFF" + b"\x00" * 60),                 # not a WAV
    b64(wav(rate=48000)),                         # wrong rate
    b64(wav(channels=2)),                         # stereo
    b64(wav(bits=8)),                             # not 16 bit
    b64(wav(fmt=3)),                              # float, not PCM
    b64(wav()[:-10]),                             # data size does not match
])
def test_bad_audio_is_refused_before_whisper(world, audio):
    c = world.login()
    r = c.post(URL, headers=c.h, json={"audio": audio})
    assert r.status_code == 400, r.text
    assert world.seen == []
    assert world.rows()[-1] == ("error", "400")


@pytest.mark.parametrize("seconds", [0.1, 30.5])
def test_too_short_or_too_long_is_refused(world, seconds):
    c = world.login()
    r = c.post(URL, headers=c.h, json={"audio": b64(wav(seconds))})
    assert r.status_code in (413, 422), r.text
    assert world.seen == []


def test_thirty_seconds_fits_the_body_limit(world):
    c = world.login()
    assert c.post(URL, headers=c.h, json={"audio": b64(wav(30.0))}).status_code == 200


def test_extra_fields_are_refused(world):
    c = world.login()
    assert c.post(URL, headers=c.h, json={"audio": b64(wav()), "send": True}).status_code == 422


def test_rate_limited_per_session(world):
    c = world.login()
    codes = [c.post(URL, headers=c.h, json={"audio": b64(wav(0.5))}).status_code for _ in range(21)]
    assert codes[:20] == [200] * 20 and codes[20] == 429


@pytest.mark.parametrize("answer", [
    lambda r: httpx.Response(500, text="boom"),
    lambda r: httpx.Response(200, text="not json"),
    lambda r: httpx.Response(200, json={"text": 5}),
    lambda r: (_ for _ in ()).throw(httpx.ConnectError("down")),
])
def test_whisper_failure_is_one_fixed_503(tmp_path, answer):
    w = World(tmp_path, answer=answer)
    c = w.login()
    r = c.post(URL, headers=c.h, json={"audio": b64(wav())})
    assert (r.status_code, r.json()["error"]["code"]) == (503, "dependency_down")
    assert w.rows()[-1] == ("error", "503")


def test_the_relay_hop_checks_whisper_under_its_certificate_name(tmp_path):
    seen = []
    client = httpx.AsyncClient(base_url="https://stt-relay:8711/v1", transport=httpx.MockTransport(
        lambda r: seen.append(r.extensions.get("sni_hostname")) or httpx.Response(200, json={"text": "add a step"})))
    app = create_app(data_dir=tmp_path / "c", clock=Clock(), audit=Rows(), transcribe=TranscribeConfig(client, server_name="egress"))
    app.state.ctx.users.add_user("alice", PW, "admin")
    c = TestClient(app, base_url=ORIGIN, headers={"Origin": ORIGIN})
    c.post("/api/login", json={"username": "alice", "password": PW})
    assert c.post(URL, headers={"X-CSRF-Token": c.get("/api/me").json()["csrf"]}, json={"audio": b64(wav())}).status_code == 200
    assert seen == ["egress"]


def test_server_name_really_checks_the_stt_certificate_through_a_relay_name(tmp_path):
    """Real TLS on loopback: the URL names a host the stt certificate does not carry (as stt-relay does); only server_name passes."""
    import ssl

    from synapse.console.transcribe_api import _whisper
    from synapse.pki.local_ca import LocalCA
    from synapse.pki.spec import IDENTITIES
    from tlsutil import NOW, _files

    ca = LocalCA.create(tmp_path / "ca", NOW)
    sctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    sctx.load_cert_chain(*_files(ca.issue(IDENTITIES["stt"], "server", NOW), tmp_path, "stt"))
    cctx = ssl.create_default_context(cadata=ca.bundle_pem(NOW).decode())

    async def answer(reader, writer):
        head = (await reader.readuntil(b"\r\n\r\n")).decode().lower()
        await reader.readexactly(int(head.split("content-length:")[1].split("\r\n")[0]))
        body = b'{"text": "add a step"}'
        writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nConnection: close\r\nContent-Length: %d\r\n\r\n%s" % (len(body), body))
        await writer.drain()
        writer.close()

    async def run(name):
        server = await asyncio.start_server(answer, "127.0.0.1", 0, ssl=sctx)
        port = server.sockets[0].getsockname()[1]
        async with server, httpx.AsyncClient(base_url=f"https://localhost:{port}/v1", verify=cctx) as client:
            try:
                return await _whisper(TranscribeConfig(client, server_name=name), wav())
            except Exception as e:  # noqa: BLE001 - the refusal is the result
                return type(e).__name__

    assert asyncio.run(run("egress")) == "add a step"
    assert asyncio.run(run(None)) == "ApiError"  # localhost is not on the certificate: the handshake fails, a 503


def test_config_from_env_is_off_until_the_url_is_set():
    from synapse.console.__main__ import transcribe_config
    assert transcribe_config({}).client is None
    cfg = transcribe_config({"CONSOLE_STT_URL": "http://stt:8711/v1", "STT_MODEL": "m1"})
    assert (str(cfg.client.base_url), cfg.model) == ("http://stt:8711/v1/", "m1")
    assert transcribe_config({"CONSOLE_STT_URL": "http://stt:8711/v1"}).model == TranscribeConfig.model
    assert transcribe_config({"CONSOLE_STT_URL": "http://stt:8711/v1", "CONSOLE_STT_SERVER_NAME": "egress"}).server_name == "egress"


def test_silence_never_reaches_whisper(world):
    c = world.login()
    r = c.post(URL, headers=c.h, json={"audio": b64(wav(2.0, loud=False))})
    assert r.json() == {"text": ""}
    assert world.seen == []


def test_a_short_burst_in_silence_is_not_speech(world):
    c = world.login()
    burst = wav(0.1)[44:] + wav(2.0, loud=False)[44:]
    head = wav(len(burst) / 32000)[:44]
    assert c.post(URL, headers=c.h, json={"audio": b64(head + burst)}).json() == {"text": ""}
    assert world.seen == []


@pytest.mark.parametrize("heard", ["Thank you.", "you", "Thanks for watching!", "[BLANK_AUDIO]", "(music)", " . ",
                                   "the the the the the the the the", "Add a step. Add a step. Add a step. Add a step."])
def test_whisper_filler_on_noise_is_dropped(tmp_path, heard):
    w = World(tmp_path, answer=lambda r: httpx.Response(200, json={"text": heard}))
    c = w.login()
    assert c.post(URL, headers=c.h, json={"audio": b64(wav())}).json() == {"text": ""}


@pytest.mark.parametrize("heard", ["Thank you, now add a step to check the balance.", "undo that", "send it to a person"])
def test_real_requests_pass_the_filter(tmp_path, heard):
    w = World(tmp_path, answer=lambda r: httpx.Response(200, json={"text": heard}))
    c = w.login()
    assert c.post(URL, headers=c.h, json={"audio": b64(wav())}).json() == {"text": heard}


def test_one_transcription_at_a_time_across_the_console_so_live_calls_keep_whisper(tmp_path):
    """Whisper is shared with live calls: the console never has two builder requests in it, across every admin."""
    gate = asyncio.Event()

    async def slow(request):
        await gate.wait()
        return httpx.Response(200, json={"text": "add a step"})
    w = World(tmp_path)
    w.app = create_app(data_dir=tmp_path / "console2", clock=Clock(), audit=w.audit,
                       transcribe=TranscribeConfig(httpx.AsyncClient(base_url="http://stt:8711/v1", transport=httpx.MockTransport(slow))))
    for name, role in (("alice", "admin"), ("bob", "admin")):
        w.app.state.ctx.users.add_user(name, PW, role)
    a, b = w.login("alice"), w.login("bob")

    async def run():
        t = httpx.AsyncClient(transport=httpx.ASGITransport(app=w.app), base_url=ORIGIN, headers={"Origin": ORIGIN})
        jar = lambda c: {**c.h, "Cookie": "; ".join(f"{k}={v}" for k, v in c.cookies.items())}
        first = asyncio.create_task(t.post(URL, headers=jar(a), json={"audio": b64(wav())}))
        await asyncio.sleep(0.05)
        second = await asyncio.wait_for(t.post(URL, headers=jar(b), json={"audio": b64(wav())}), 5)  # no lock: both would wait
        gate.set()
        return (await first).status_code, second.status_code
    assert asyncio.run(run()) == (200, 429)


def test_a_slow_whisper_within_the_deadline_still_answers(tmp_path):
    """A paged-out model took 23 s live: the console waits up to its deadline instead of a shorter per-read timeout."""
    async def slow(request):
        await asyncio.sleep(0.3)
        return httpx.Response(200, json={"text": "add a step"})
    w = World(tmp_path)
    w.app = create_app(data_dir=tmp_path / "c2", clock=Clock(), audit=w.audit, transcribe=TranscribeConfig(
        httpx.AsyncClient(base_url="http://stt:8711/v1", transport=httpx.MockTransport(slow)), deadline=2.0))
    w.app.state.ctx.users.add_user("alice", PW, "admin")
    c = w.login()
    assert c.post(URL, headers=c.h, json={"audio": b64(wav())}).json() == {"text": "add a step"}


def test_past_the_deadline_is_a_503_and_frees_whisper_for_the_next_utterance(tmp_path):
    calls = []

    async def stuck_once(request):
        calls.append(1)
        if len(calls) == 1:
            await asyncio.sleep(5)
        return httpx.Response(200, json={"text": "add a step"})
    w = World(tmp_path)
    w.app = create_app(data_dir=tmp_path / "c2", clock=Clock(), audit=w.audit, transcribe=TranscribeConfig(
        httpx.AsyncClient(base_url="http://stt:8711/v1", transport=httpx.MockTransport(stuck_once)), deadline=0.2))
    w.app.state.ctx.users.add_user("alice", PW, "admin")
    c = w.login()
    r = c.post(URL, headers=c.h, json={"audio": b64(wav())})
    assert (r.status_code, r.json()["error"]["code"]) == (503, "dependency_down")
    assert c.post(URL, headers=c.h, json={"audio": b64(wav())}).json() == {"text": "add a step"}  # not 429: the lock was released


def test_each_transcription_opens_its_own_connection(world):
    """Whisper closes an idle connection after 5 s and the relay passes that on late: a pooled one could die mid-request."""
    c = world.login()
    c.post(URL, headers=c.h, json={"audio": b64(wav())})
    assert world.seen[0].headers["connection"] == "close"


def test_the_whisper_client_waits_for_a_slow_handshake_and_a_cold_model():
    from synapse.console.__main__ import transcribe_config
    from synapse.console.transcribe_api import CONNECT, DEADLINE
    t = transcribe_config({"CONSOLE_STT_URL": "http://stt:8711/v1"}).client.timeout
    assert (t.connect, t.read) == (CONNECT, DEADLINE)
    assert CONNECT >= 10 and DEADLINE >= 45  # live: a 2 s connect budget and a 20 s read both failed under host load
