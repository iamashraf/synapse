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
