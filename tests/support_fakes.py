"""A word-bag embedder for the support matcher: no model file, deterministic. Two texts are close when they share content words."""
import zlib

import numpy as np

from synapse.knowledge.support import _STOP, _stem, _words

DIM = 256


class BagEmbedder:
    def embed(self, texts, *, query=False):
        out = np.zeros((len(texts), DIM), dtype=np.float32)
        for i, t in enumerate(texts):
            for w in {_stem(w) for w in _words(t) if w not in _STOP}:  # like a real embedder, flip words move it too
                out[i, zlib.crc32(w.encode()) % DIM] += 1.0
        norms = np.linalg.norm(out, axis=1, keepdims=True)
        return out / np.where(norms == 0, 1.0, norms)


class DownEmbedder:
    def embed(self, texts, *, query=False):
        raise RuntimeError("embedder down")


def bag_matcher():
    from synapse.knowledge.support import SupportMatcher
    return SupportMatcher(BagEmbedder(), min_cosine=0.45, min_overlap=0.5, min_tail_cosine=0.3)
