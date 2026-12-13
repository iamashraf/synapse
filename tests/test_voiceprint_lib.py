import builtins
import logging
import tomllib
from pathlib import Path

import numpy as np
import pytest

from synapse.voiceprint import EMBEDDING_DIM, MAX_PROBE_SECONDS, MIN_PROBE_SECONDS, audio, embedder
from synapse.voiceprint.audio import add_noise, cosine, make_template, opus_roundtrip
from synapse.voiceprint.embedder import MODEL_SHA256, Embedder, load_embedder
from synapse.voiceprint.features import fbank, to_16k_mono, trim_silence
from tests.voiceprint_fakes import FakeEmbedder, unit

PKG = Path("synapse/voiceprint")


def harmonic(f0: float, seconds: float, sr: int = 16000) -> np.ndarray:
    t = np.arange(int(seconds * sr)) / sr
    x = sum(np.sin(2 * np.pi * f0 * k * t) / k for k in range(1, 12)) * (1 + 0.3 * np.sin(2 * np.pi * 4 * t))
    return (0.3 * x / np.abs(x).max()).astype(np.float32)


@pytest.fixture(scope="session")
def emb():
    return Embedder()


@pytest.mark.needs_models
@pytest.mark.needs_models
def test_embedding_shape_norm_and_determinism(emb):
    x = harmonic(f0=140, seconds=3)
    a, b = emb._embed(x), emb._embed(x)
    assert a.shape == (256,) and a.dtype == np.float32
    assert abs(np.linalg.norm(a) - 1) < 1e-5 and np.array_equal(a, b)


def test_embedder_refuses_wrong_hash(tmp_path):
    p = tmp_path / "m.onnx"
    p.write_bytes(b"not a model")
    with pytest.raises(ValueError, match="hash"):
        Embedder(p)


def test_embedder_refuses_non_onnx_suffix(tmp_path):
    p = tmp_path / "m.pkl"
    p.write_bytes(b"x")
    with pytest.raises(ValueError, match="onnx"):
        Embedder(p)


@pytest.mark.needs_models
@pytest.mark.needs_models
def test_embedder_loads_the_verified_bytes_not_the_path(monkeypatch):
    seen = []
    real = embedder.ort.InferenceSession
    monkeypatch.setattr(embedder.ort, "InferenceSession", lambda src, *a, **kw: seen.append(src) or real(src, *a, **kw))
    Embedder()
    assert isinstance(seen[0], bytes)


@pytest.mark.needs_models
@pytest.mark.needs_models
def test_embedder_refuses_wrong_output_size(monkeypatch):
    monkeypatch.setattr(embedder, "EMBEDDING_DIM", 128)
    with pytest.raises(ValueError, match="256|128|output"):
        Embedder()


def test_load_embedder_returns_none_and_warns_once(tmp_path, monkeypatch, caplog):
    monkeypatch.setenv("VOICEPRINT_MODEL", str(tmp_path / "missing.onnx"))
    assert load_embedder() is None
    assert [r.getMessage() for r in caplog.records] == ["voiceprint model unavailable: FileNotFoundError"]


def test_load_embedder_logs_no_exception_text_or_path(tmp_path, monkeypatch, caplog):
    p = tmp_path / "secret-dir.onnx"
    p.write_bytes(b"junk")
    monkeypatch.setenv("VOICEPRINT_MODEL", str(p))
    assert load_embedder() is None
    assert [r.getMessage() for r in caplog.records] == ["voiceprint model unavailable: ValueError: voiceprint model hash mismatch"]
    assert all(r.exc_info is None for r in caplog.records)
    assert "secret-dir" not in caplog.text


@pytest.mark.needs_models
@pytest.mark.needs_models
def test_short_or_silent_probe_returns_none(emb):
    assert emb.embed_utterance(harmonic(140, 0.5), 16000) is None
    assert emb.embed_utterance(np.zeros(48000, np.float32), 16000) is None


@pytest.mark.needs_models
@pytest.mark.needs_models
def test_probe_is_embedded_capped_and_never_written_or_logged(emb, tmp_path, monkeypatch, caplog):
    caplog.set_level(logging.DEBUG)
    monkeypatch.chdir(tmp_path)
    real_open = builtins.open

    def no_write(file, mode="r", *a, **k):
        assert not set(mode) & set("wax+"), f"opened {file} for writing"
        return real_open(file, mode, *a, **k)

    monkeypatch.setattr(builtins, "open", no_write)
    seen = []
    real = emb._embed
    monkeypatch.setattr(emb, "_embed", lambda x: seen.append(len(x)) or real(x))
    v = emb.embed_utterance(harmonic(140, 12, 24000), 24000)
    assert v.shape == (EMBEDDING_DIM,) and seen == [int(MAX_PROBE_SECONDS * 16000)]
    assert list(tmp_path.iterdir()) == [] and caplog.records == []


def test_trim_silence_keeps_speech_span():
    x = np.concatenate([np.zeros(16000), harmonic(140, 1), np.zeros(16000)]).astype(np.float32)
    assert 1.0 <= len(trim_silence(x)) / 16000 <= 1.3
    assert len(trim_silence(np.zeros(16000, np.float32))) == 0


def test_to_16k_accepts_int16_and_float32():
    f = harmonic(140, 1, 24000)
    a = to_16k_mono((f * 32767).astype(np.int16), 24000)
    b = to_16k_mono(f, 24000)
    assert a.dtype == b.dtype == np.float32 and abs(len(a) - len(b)) <= 1
    assert np.abs(a).max() <= 1 and np.abs(b).max() <= 1 and np.abs(a).max() > 0.1


def test_fbank_shape():
    m = fbank(harmonic(140, 1))
    assert m.dtype == np.float32 and m.shape[0] == 1 and m.shape[2] == 80 and 90 <= m.shape[1] <= 100


def test_model_sha_constant_matches_manifest():
    files = tomllib.loads(Path("deploy/manifest.toml").read_text())["file"]
    (entry,) = [f for f in files if f["name"] == "wespeaker-resnet34-lm"]
    assert entry["sha256"] == MODEL_SHA256 and entry["approved"] is True


def test_opus_roundtrip_keeps_length_close():
    x = harmonic(140, 2)
    y = opus_roundtrip(x)
    assert y.dtype == np.float32 and abs(len(y) - len(x)) <= 0.05 * len(x)


def test_add_noise_hits_the_snr():
    x = harmonic(140, 2)
    n = add_noise(x, 20, np.random.default_rng(0)) - x
    assert abs(10 * np.log10(np.mean(x**2) / np.mean(n**2)) - 20) < 0.5


def test_no_pickle_anywhere_in_the_package():
    src = "".join(p.read_text() for p in PKG.glob("*.py"))
    assert "pickle" not in src and "np.load" not in src and "allow_pickle" not in src


def test_package_never_logs_audio_or_embeddings():
    import re
    src = "".join(p.read_text() for p in PKG.glob("*.py"))
    assert re.findall(r"\blog\.\w+\([^)]*\)", src) == ['log.warning("voiceprint model unavailable: %s", why)']
    assert "print(" not in src

def test_template_is_unit_norm_mean():
    t = make_template([unit(0), unit(1)])
    assert abs(np.linalg.norm(t) - 1) < 1e-6 and np.allclose(t, (unit(0) + unit(1)) / np.sqrt(2))
    assert cosine(unit(0), unit(0)) == pytest.approx(1) and cosine(unit(0), unit(1)) == pytest.approx(0)


def test_fake_embedder_matches_the_real_contract():
    f = FakeEmbedder()
    assert f.embed_utterance(np.zeros(8000), 16000) is None
    assert np.array_equal(f.embed_utterance(np.zeros(32000), 16000), unit(0)) and f.calls == 2
    assert MIN_PROBE_SECONDS == 1.5 and audio is not None


@pytest.mark.parametrize("dtype", [np.int32, np.uint8])
def test_to_16k_mono_refuses_a_dtype_with_no_known_scale(dtype):
    with pytest.raises(ValueError, match="int16 or float"):
        to_16k_mono(np.zeros(160, dtype), 16000)
