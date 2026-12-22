"""The real bge-small model. The tests that load it (needs_models) fail, never skip, when the model files are missing."""
import os
import re
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest
from scan_roots import KNOWLEDGE, package_files

from synapse.memory.embed import QUERY_INSTRUCTION, BgeEmbedder, model_dir

ROOT = Path(__file__).resolve().parent.parent
HUB_CALLS = re.compile(r"from_pretrained|hf_hub_download|snapshot_download|huggingface_hub")


@pytest.fixture(scope="session")
def bge():
    d = model_dir()
    if not (d / "model.onnx").is_file() or not (d / "tokenizer.json").is_file():
        raise FileNotFoundError(f"bge-small model files missing in {d}; run scripts/fetch_models.py")
    return BgeEmbedder(d)


@pytest.mark.needs_models
def test_shape_and_norm(bge):
    v = bge.embed(["a", "b c"])
    assert v.shape == (2, 384) and v.dtype == np.float32 and np.allclose(np.linalg.norm(v, axis=1), 1, atol=1e-5)
    assert bge.embed([]).shape == (0, 384)


@pytest.mark.needs_models
def test_paraphrase_beats_unrelated(bge):
    q = bge.embed(["how much does it cost to send money abroad"], query=True)[0]
    near, far = bge.embed(["Fees > Sending money abroad\nA SWIFT payment costs £15.", "Lost cards > Report it\nCall us at once."])
    assert q @ near > q @ far


@pytest.mark.needs_models
def test_query_instruction_changes_the_vector(bge):
    plain, instructed = bge.embed(["send money abroad"]), bge.embed(["send money abroad"], query=True)
    assert not np.allclose(plain, instructed)
    assert np.allclose(instructed, bge.embed([QUERY_INSTRUCTION + "send money abroad"]), atol=1e-5)


@pytest.mark.needs_models
def test_batches_match_single_embeddings(bge):
    texts = [f"passage number {i} " * (i % 7 + 1) for i in range(40)]
    single = np.vstack([bge.embed([t]) for t in texts])
    assert np.allclose(bge.embed(texts), single, atol=1e-4)


@pytest.mark.needs_models
def test_long_text_is_truncated_not_rejected(bge):
    assert bge.embed(["word " * 2000]).shape == (1, 384)


@pytest.mark.needs_models
def test_count_tokens_is_not_truncated(bge):
    assert bge.count_tokens("word " * 700) >= 700
    assert bge.count_tokens("") == 0


def test_missing_model_names_file(tmp_path):
    with pytest.raises(FileNotFoundError, match="model.onnx.*fetch_models.py"):
        BgeEmbedder(tmp_path)


def test_missing_tokenizer_names_file(tmp_path):
    (tmp_path / "model.onnx").write_bytes(b"")
    with pytest.raises(FileNotFoundError, match="tokenizer.json.*fetch_models.py"):
        BgeEmbedder(tmp_path)


def test_model_dir_reads_env_at_call_time(monkeypatch, tmp_path):
    monkeypatch.setenv("KNOWLEDGE_MODEL_DIR", str(tmp_path))
    assert model_dir() == tmp_path
    monkeypatch.delenv("KNOWLEDGE_MODEL_DIR")
    assert model_dir() == ROOT / "models" / "bge-small-en-v1.5"


def test_offline_and_telemetry_settings_in_process():
    code = ("import os, sys; import synapse.memory.embed; "
            "print(os.environ.get('HF_HUB_OFFLINE'), os.environ.get('TOKENIZERS_PARALLELISM'), "
            "os.environ.get('ORT_DISABLE_TELEMETRY'), 'huggingface_hub' in sys.modules)")
    env = {k: v for k, v in os.environ.items() if k not in {"HF_HUB_OFFLINE", "TOKENIZERS_PARALLELISM", "ORT_DISABLE_TELEMETRY"}}
    r = subprocess.run([sys.executable, "-c", code], cwd=ROOT, env=env, capture_output=True, text=True, timeout=60)
    assert r.stdout.split() == ["1", "false", "1", "False"], r.stderr


def test_no_hub_calls_in_source():
    sources = package_files(KNOWLEDGE) + [ROOT / "synapse" / "memory" / "embed.py"]   # the embedder moved out of the knowledge package
    eval_script = ROOT / "scripts" / "eval_retrieval.py"
    sources += [eval_script] if eval_script.exists() else []
    hits = [f"{p.relative_to(ROOT)}:{n}" for p in sources for n, line in enumerate(p.read_text().splitlines(), 1) if HUB_CALLS.search(line)]
    assert not hits, hits
