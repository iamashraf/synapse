"""The MLX speech server behind mutual TLS: synapse/tls/serve_tts.py and the TTS_HOST policy table."""
import httpx
import pytest
from fastapi import FastAPI

from synapse.pki.spec import AGENTS
from synapse.tls import policies
from synapse.tls.asgi import Listener
from tests.test_tls_runtime import stub_mlx_app
from tests.tlsutil import NOW, LiveServer, make_pki, raw_ctx


def test_the_policy_allows_speech_to_the_agents_and_health_to_ops_and_nothing_else():
    assert policies.TTS_HOST == {
        "POST /v1/audio/speech": AGENTS,
        "GET /v1/models": AGENTS | {"ops"},
    }


def test_every_agent_identity_may_ask_for_speech_and_nobody_else_may():
    who = policies.TTS_HOST["POST /v1/audio/speech"]
    assert AGENTS <= who and "agent" in who
    assert not who & {"console", "ops", "browser", "callstate", "memory", "knowledge", "e2e", "*"}


def test_the_stt_policy_is_unchanged_by_the_new_table():
    assert "POST /v1/audio/speech" not in policies.STT


def test_the_wrapper_refuses_every_other_path_and_method(tmp_path):
    from synapse.tls.serve_tts import build_app
    make_pki(tmp_path, NOW)
    live = tmp_path / "live"
    app: FastAPI = stub_mlx_app()
    app.get("/v1/audio/voices")(lambda: {})  # a real mlx_audio route the stub lacks
    listener = Listener("tts", "127.0.0.1", 0, live / "stt-server", True)
    routes = [("GET", "/"), ("GET", "/v1/models"), ("POST", "/v1/models"), ("DELETE", "/v1/models"), ("GET", "/v1/audio/voices"),
              ("POST", "/v1/audio/speech"), ("GET", "/v1/audio/speech"), ("PUT", "/v1/audio/speech"),
              ("POST", "/v1/audio/transcriptions")]
    expected = {
        "agent-client": {("POST", "/v1/audio/speech"), ("GET", "/v1/models")},
        "ops-client": {("GET", "/v1/models")},
        "console-client": set(),
    }
    with LiveServer(build_app(app), [listener], policies.TTS_HOST, complete=False) as server:
        for client, ok in expected.items():
            with httpx.Client(verify=raw_ctx(live, client), timeout=10) as c:
                for method, path in routes:
                    r = c.request(method, f"https://127.0.0.1:{server.ports['tts']}{path}", extensions={"sni_hostname": "host.containers.internal"})
                    if (method, path) in ok:
                        assert r.status_code == 200, (client, method, path)
                    else:  # 405: the right path, a method the app has no route for; refused all the same
                        assert r.status_code in (403, 405), (client, method, path, r.status_code)
                        assert r.status_code == 403 or (method, path) in {("GET", "/v1/audio/speech"), ("PUT", "/v1/audio/speech")}
        with pytest.raises(httpx.TransportError):  # no certificate, no handshake
            with httpx.Client(verify=raw_ctx(live, None), timeout=10) as c:
                c.get(f"https://127.0.0.1:{server.ports['tts']}/v1/models", extensions={"sni_hostname": "host.containers.internal"})


def test_the_launcher_defaults_to_port_8713_and_the_stt_certificate_folder():
    import inspect

    from synapse.tls import serve_tts
    src = inspect.getsource(serve_tts)
    assert 'default=8713' in src and 'TTS_HOST' in src and "mlx_audio.server import app" in src and "patch_speech(TTSExecutionAdapter)" in src


def test_speech_voices_leading_zeros_and_is_trimmed_unless_streamed():
    from types import SimpleNamespace as NS

    import numpy as np

    from synapse.tls.serve_tts import patch_speech, speak_zeros

    assert speak_zeros("+1 555 010 0193, agent 007.") == "+1 555 0 1 0 0 1 9 3, agent 0 0 7."
    assert speak_zeros("010-0193 ID-0042") == "0 1 0- 0 1 9 3 ID- 0 0 4 2"
    same = "0.5 1.0850 9:00 09:00 $0.50 $2,450.75 100 10,000 05/06/2026 05th A007 192.168.0.01"
    assert speak_zeros(same) == same

    class Adapter:
        def run_serial(self, request):
            r = request.payload.request
            self.heard = r.input
            self._emit_audio(request, r, np.concatenate([np.zeros(1000), np.ones(100), np.zeros(1000)]), 1000)

        def _emit_audio(self, request, speech_request, audio, sample_rate):
            self.samples = len(audio)

    patch_speech(Adapter)
    for stream, samples in ((False, 50 + 100 + 200), (True, 2100)):
        a = Adapter()
        a.run_serial(NS(payload=NS(request=NS(input="007", stream=stream))))
        assert (a.heard, a.samples) == ("0 0 7", samples)
