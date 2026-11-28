"""Local bge-small-en-v1.5 embeddings: ONNX Runtime on CPU, tokenizer from the manifest-verified local file only."""
import hashlib
import os

# set before onnxruntime and tokenizers load: no hub access, no tokenizer threads, no ORT telemetry
os.environ["HF_HUB_OFFLINE"] = "1"
os.environ["TOKENIZERS_PARALLELISM"] = "false"
os.environ["ORT_DISABLE_TELEMETRY"] = "1"

from pathlib import Path  # noqa: E402
from typing import Protocol  # noqa: E402

import numpy as np  # noqa: E402
import onnxruntime as ort  # noqa: E402
from tokenizers import Tokenizer  # noqa: E402

QUERY_INSTRUCTION = "Represent this sentence for searching relevant passages: "   # from the model card
MAX_LENGTH = 512
BATCH = 32
THREADS = 2   # starting value
DEFAULT_DIR = Path(__file__).resolve().parents[2] / "models" / "bge-small-en-v1.5"


class Embedder(Protocol):
    def embed(self, texts: list[str], *, query: bool = False) -> np.ndarray: ...


def model_dir() -> Path:
    return Path(os.environ.get("KNOWLEDGE_MODEL_DIR") or DEFAULT_DIR)


def model_id(model_dir: Path) -> str | None:
    """SHA-256 over the model and tokenizer files and the embedding settings: the passage vector cache file is reused only for the
    same model. None when the files are missing (then the cache stays in memory)."""
    h = hashlib.sha256(f"cls-l2:{MAX_LENGTH}".encode())
    try:
        for name in ("model.onnx", "tokenizer.json"):
            with open(Path(model_dir) / name, "rb") as f:
                h.update(hashlib.file_digest(f, "sha256").digest())
    except OSError:
        return None
    return h.hexdigest()


def _require(path: Path) -> str:
    if not path.is_file():
        raise FileNotFoundError(f"{path} is missing; run scripts/fetch_models.py")
    return str(path)


class TokenCounter:
    """The model's token count for chunking, from tokenizer.json alone: no truncation, no padding, no special tokens."""

    def __init__(self, model_dir: Path):
        self._counter = Tokenizer.from_file(_require(Path(model_dir) / "tokenizer.json"))
        self._counter.no_truncation()
        self._counter.no_padding()

    def count_tokens(self, text: str) -> int:
        return len(self._counter.encode(text, add_special_tokens=False).ids)


class BgeEmbedder(TokenCounter):
    def __init__(self, model_dir: Path):
        model_dir = Path(model_dir)
        model_file = _require(model_dir / "model.onnx")
        super().__init__(model_dir)
        self._tokenizer = Tokenizer.from_file(_require(model_dir / "tokenizer.json"))
        self._tokenizer.enable_truncation(MAX_LENGTH)
        self._tokenizer.enable_padding(pad_id=self._tokenizer.token_to_id("[PAD]"), pad_token="[PAD]")
        ort.disable_telemetry_events()
        options = ort.SessionOptions()
        options.intra_op_num_threads = THREADS
        self._session = ort.InferenceSession(model_file, options, providers=["CPUExecutionProvider"])
        self._inputs = {i.name for i in self._session.get_inputs()}
        self.dim = int(self._session.get_outputs()[0].shape[-1])

    def embed(self, texts: list[str], *, query: bool = False) -> np.ndarray:
        if query:
            texts = [QUERY_INSTRUCTION + t for t in texts]
        out = [np.empty((0, self.dim), dtype=np.float32)]
        for start in range(0, len(texts), BATCH):
            encodings = self._tokenizer.encode_batch(texts[start:start + BATCH])
            feed = {
                "input_ids": np.array([e.ids for e in encodings], dtype=np.int64),
                "attention_mask": np.array([e.attention_mask for e in encodings], dtype=np.int64),
                "token_type_ids": np.array([e.type_ids for e in encodings], dtype=np.int64),
            }
            hidden = self._session.run(None, {k: v for k, v in feed.items() if k in self._inputs})[0]
            cls = hidden[:, 0].astype(np.float32)   # CLS pooling (1_Pooling/config.json), then L2 normalisation
            out.append(cls / np.linalg.norm(cls, axis=1, keepdims=True))
        return np.vstack(out)
