"""POST /api/studio/chat/transcribe: builder-chat dictation through the local Whisper. The route only turns audio into text for the
admin's message box; sending stays the normal message route. A fake Whisper (httpx.MockTransport) stands in for mlx_audio."""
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


def wav(seconds=1.0, rate=16000, channels=1, bits=16, fmt=1):
    data = b"\x00\x01" * int(seconds * rate * channels)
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


def test_config_from_env_is_off_until_the_url_is_set():
    from synapse.console.__main__ import transcribe_config
    assert transcribe_config({}).client is None
    cfg = transcribe_config({"CONSOLE_STT_URL": "http://stt:8711/v1", "STT_MODEL": "m1"})
    assert (str(cfg.client.base_url), cfg.model) == ("http://stt:8711/v1/", "m1")
    assert transcribe_config({"CONSOLE_STT_URL": "http://stt:8711/v1"}).model == TranscribeConfig.model
