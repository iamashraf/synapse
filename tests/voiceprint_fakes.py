"""Stand-in for the voiceprint Embedder: no model, no audio maths."""
import numpy as np

from synapse.voiceprint import EMBEDDING_DIM, MIN_PROBE_SECONDS


def unit(i: int) -> np.ndarray:
    v = np.zeros(EMBEDDING_DIM, np.float32)
    v[i] = 1.0
    return v


class FakeEmbedder:
    def __init__(self, vector: np.ndarray | None = None, *, min_seconds: float = MIN_PROBE_SECONDS):
        self.vector = unit(0) if vector is None else vector
        self.min_seconds = min_seconds
        self.calls = 0

    def embed_utterance(self, pcm: np.ndarray, sample_rate: int) -> np.ndarray | None:
        self.calls += 1
        return None if len(pcm) / sample_rate < self.min_seconds else self.vector
