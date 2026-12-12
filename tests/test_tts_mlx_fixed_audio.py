"""The MLX speech server (STACK_TTS_MLX=1): the worker takes the model name and the TLS server name from the environment."""
import io
import json
import wave

import httpx
import pytest

from synapse.workers import fixed_audio, faults

MLX = "mlx-community/Kokoro-82M-bf16"


def wav() -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(24000)
        w.writeframes(b"\x00\x00" * 4800)
    return buf.getvalue()


@pytest.fixture(autouse=True)
def cache(tmp_path, monkeypatch):
    monkeypatch.setenv("FIXED_AUDIO_DIR", str(tmp_path))
    monkeypatch.delenv("TTS_MODEL_REV", raising=False)
    monkeypatch.delenv("TTS_MODEL", raising=False)
    monkeypatch.delenv("TTS_SERVER_NAME", raising=False)
    fixed_audio._memory.clear()
    fixed_audio.fixed_keys.cache_clear()


def test_the_model_defaults_to_kokoro_and_follows_tts_model(monkeypatch):
    assert fixed_audio.model() == "kokoro"
    monkeypatch.setenv("TTS_MODEL", MLX)
    assert fixed_audio.model() == MLX


def test_a_model_change_never_reads_the_other_models_audio(monkeypatch):
    onnx = fixed_audio._fixed_key("Hello.")
    monkeypatch.setenv("TTS_MODEL", MLX)
    assert fixed_audio._fixed_key("Hello.") != onnx


def test_warm_up_asks_for_the_env_model(monkeypatch):
    monkeypatch.setenv("TTS_MODEL", MLX)
    seen = []

    def handler(request):
        seen.append(json.loads(request.content)["model"])
        return httpx.Response(200, content=wav())
    assert fixed_audio.warm("http://tts/v1", transport=httpx.MockTransport(handler)) > 0
    assert set(seen) == {MLX}


def test_the_live_client_asks_for_the_env_model(monkeypatch):
    monkeypatch.setenv("TTS_MODEL", MLX)
    t = fixed_audio.cached_tts(base_url="http://tts/v1", api_key="local")
    assert t._opts.model == MLX


def test_the_live_client_defaults_to_kokoro():
    assert fixed_audio.cached_tts(base_url="http://tts/v1", api_key="local")._opts.model == "kokoro"


def test_tts_server_name_reaches_the_https_client(monkeypatch):
    got = []
    monkeypatch.setattr(fixed_audio, "openai_client", lambda url, server_name=None: got.append((url, server_name)))
    url = "https://host.containers.internal:8713/v1"
    monkeypatch.setenv("TTS_SERVER_NAME", "egress")
    fixed_audio.cached_tts(base_url=url, api_key="local")
    assert got == [(url, "egress")]
    got.clear()
    monkeypatch.delenv("TTS_SERVER_NAME")
    fixed_audio.cached_tts(base_url=url, api_key="local")
    assert got == [(url, None)]


def test_the_tts_health_probe_path_follows_tts_health_path(monkeypatch):
    seen = []
    real = httpx.Client
    monkeypatch.setattr(httpx, "Client", lambda **kw: real(transport=httpx.MockTransport(lambda r: seen.append(str(r.url)) or httpx.Response(200)), timeout=kw["timeout"]))
    monkeypatch.setenv("TTS_URL", "http://host.containers.internal:8713/v1")
    monkeypatch.delenv("TTS_HEALTH_PATH", raising=False)
    faults.default_probes()["tts"]()
    monkeypatch.setenv("TTS_HEALTH_PATH", "/v1/models")  # mlx_audio.server has no /healthz
    faults.default_probes()["tts"]()
    assert seen == ["http://host.containers.internal:8713/healthz", "http://host.containers.internal:8713/v1/models"]


def test_the_tts_health_probe_checks_the_certificate_for_tts_server_name(monkeypatch):
    seen = []
    real = httpx.Client
    monkeypatch.setattr(httpx, "Client", lambda **kw: real(transport=httpx.MockTransport(lambda r: seen.append(r.extensions.get("sni_hostname")) or httpx.Response(200)), timeout=kw["timeout"]))
    monkeypatch.setenv("TTS_URL", "http://model-relay:8713/v1")
    monkeypatch.delenv("TTS_SERVER_NAME", raising=False)
    faults.default_probes()["tts"]()
    monkeypatch.setenv("TTS_SERVER_NAME", "egress")
    faults.default_probes()["tts"]()
    assert seen == [None, "egress"]


def test_warm_up_checks_the_certificate_for_tts_server_name(monkeypatch):
    seen = set()

    def handler(request):
        seen.add(request.extensions.get("sni_hostname"))
        return httpx.Response(200, content=wav())
    monkeypatch.setenv("TTS_SERVER_NAME", "egress")
    assert fixed_audio.warm("http://tts/v1", transport=httpx.MockTransport(handler)) > 0
    assert seen == {"egress"}
