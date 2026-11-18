"""The worker start-up check for voice authentication (needs neither kaldi_native_fbank nor the model)."""

def test_voice_auth_on_with_kaldi_missing_stops_the_worker_at_start(monkeypatch, tmp_path):
    import sys

    import pytest

    from synapse.workers.common import load_voice_embedder
    model = tmp_path / "m.onnx"
    model.write_bytes(b"x")
    monkeypatch.setenv("VOICEPRINT_MODEL", str(model))
    monkeypatch.setitem(sys.modules, "kaldi_native_fbank", None)  # an import of it fails
    for m in ("synapse.voiceprint.embedder", "synapse.voiceprint.features"):
        monkeypatch.delitem(sys.modules, m, raising=False)
    with pytest.raises(RuntimeError, match="kaldi_native_fbank"):
        load_voice_embedder()


def test_voice_auth_off_imports_nothing(monkeypatch, tmp_path):
    import sys

    from synapse.workers.common import load_voice_embedder
    monkeypatch.setenv("VOICEPRINT_MODEL", str(tmp_path / "absent.onnx"))
    monkeypatch.setitem(sys.modules, "kaldi_native_fbank", None)
    for m in ("synapse.voiceprint.embedder", "synapse.voiceprint.features"):
        monkeypatch.delitem(sys.modules, m, raising=False)
    assert load_voice_embedder() is None and "synapse.voiceprint.embedder" not in sys.modules
