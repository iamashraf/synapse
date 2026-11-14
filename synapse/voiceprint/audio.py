"""Test-signal and scoring helpers. Ported from spikes/voiceprint/run.py."""
import io
from collections.abc import Sequence

import av
import numpy as np

from synapse.voiceprint.features import to_16k_mono


def opus_roundtrip(pcm16k: np.ndarray, kbps: int = 24) -> np.ndarray:
    """Encode mono 48 kHz libopus at kbps, decode, return float32 at 16 kHz."""
    pcm = (np.clip(_resample(pcm16k, 16000, 48000), -1, 1) * 32767).astype(np.int16)
    buf = io.BytesIO()
    with av.open(buf, "w", format="ogg") as c:
        st = c.add_stream("libopus", rate=48000, layout="mono")
        st.bit_rate = kbps * 1000
        for i in range(0, len(pcm) - 959, 960):
            f = av.AudioFrame.from_ndarray(pcm[None, i : i + 960], format="s16", layout="mono")
            f.sample_rate = 48000
            f.pts = i
            c.mux(st.encode(f))
        c.mux(st.encode(None))
    buf.seek(0)
    with av.open(buf) as c:
        y = np.concatenate([np.asarray(f.to_ndarray(), np.float32).reshape(-1) for f in c.decode(audio=0)])
    if y.dtype != np.float32 or np.abs(y).max() > 1.5:
        y = y / 32768
    return to_16k_mono(y.astype(np.float32), 48000)


def _resample(x: np.ndarray, sr_in: int, sr_out: int) -> np.ndarray:
    rs = av.AudioResampler(format="flt", layout="mono", rate=sr_out)
    f = av.AudioFrame.from_ndarray(x[None, :].astype(np.float32), format="flt", layout="mono")
    f.sample_rate = sr_in
    return np.concatenate([np.asarray(g.to_ndarray()).reshape(-1) for g in rs.resample(f) + rs.resample(None)])


def add_noise(x: np.ndarray, snr_db: float, rng: np.random.Generator) -> np.ndarray:
    n = rng.standard_normal(len(x)).astype(np.float32)
    n *= np.sqrt(np.mean(x**2) / 10 ** (snr_db / 10)) / np.sqrt(np.mean(n**2))
    return x + n


def cosine(a: np.ndarray, b: np.ndarray) -> float:
    return float(np.dot(a, b) / (np.linalg.norm(a) * np.linalg.norm(b)))


def make_template(embeddings: Sequence[np.ndarray]) -> np.ndarray:
    m = np.mean(embeddings, axis=0)
    return (m / np.linalg.norm(m)).astype(np.float32)
