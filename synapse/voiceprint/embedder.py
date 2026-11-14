"""WeSpeaker ONNX embedder. The model is read once, hash-checked, and loaded from those bytes (no second read of the path)."""
import hashlib
import logging
import os
from pathlib import Path

import numpy as np
import onnxruntime as ort

from synapse.voiceprint import EMBEDDING_DIM, MAX_PROBE_SECONDS, MIN_PROBE_SECONDS
from synapse.voiceprint.features import fbank, to_16k_mono, trim_silence

log = logging.getLogger(__name__)
MODEL_SHA256 = "7bb2f06e9df17cdf1ef14ee8a15ab08ed28e8d0ef5054ee135741560df2ec068"


class Embedder:
    def __init__(self, model_path: Path | None = None):
        path = Path(model_path or os.environ.get("VOICEPRINT_MODEL") or "models/wespeaker-resnet34-lm.onnx")
        if path.suffix != ".onnx":
            raise ValueError("voiceprint model must be an .onnx file")
        data = path.read_bytes()
        if hashlib.sha256(data).hexdigest() != MODEL_SHA256:
            raise ValueError("voiceprint model hash mismatch")
        opts = ort.SessionOptions()
        opts.intra_op_num_threads = 1
        self._s = ort.InferenceSession(data, opts, providers=["CPUExecutionProvider"])
        if self._s.get_outputs()[0].shape[-1] != EMBEDDING_DIM:
            raise ValueError(f"voiceprint model output size is not {EMBEDDING_DIM}")
        self._in = self._s.get_inputs()[0].name

    def embed(self, pcm16k: np.ndarray) -> np.ndarray:
        e = self._s.run(None, {self._in: fbank(pcm16k)})[0][0]
        return (e / np.linalg.norm(e)).astype(np.float32)

    def embed_utterance(self, pcm: np.ndarray, sample_rate: int) -> np.ndarray | None:
        x = trim_silence(to_16k_mono(pcm, sample_rate))[: int(MAX_PROBE_SECONDS * 16000)]
        return self.embed(x) if len(x) >= MIN_PROBE_SECONDS * 16000 else None


def load_embedder() -> Embedder | None:
    try:
        return Embedder()
    except Exception as e:
        log.warning("voiceprint model unavailable: %s", type(e).__name__)
        return None
