"""Audio to model input."""
import av
import kaldi_native_fbank as knf
import numpy as np


def resample(x: np.ndarray, sr_in: int, sr_out: int) -> np.ndarray:
    rs = av.AudioResampler(format="flt", layout="mono", rate=sr_out)
    f = av.AudioFrame.from_ndarray(x[None, :].astype(np.float32), format="flt", layout="mono")
    f.sample_rate = sr_in
    return np.concatenate([np.asarray(g.to_ndarray()).reshape(-1) for g in rs.resample(f) + rs.resample(None)])


def to_16k_mono(pcm: np.ndarray, sample_rate: int) -> np.ndarray:
    """int16 PCM is scaled to [-1, 1]; a float array is taken as already in that range. Any other dtype has no known scale."""
    if pcm.dtype != np.int16 and pcm.dtype.kind != "f":
        raise ValueError(f"pcm must be int16 or float, not {pcm.dtype}")
    x = pcm.astype(np.float32) / 32768 if pcm.dtype == np.int16 else pcm.astype(np.float32)
    return x if sample_rate == 16000 else resample(x, sample_rate, 16000)


def trim_silence(pcm16k: np.ndarray, floor_db: float = -40.0, pad_s: float = 0.1) -> np.ndarray:
    n = 320
    frames = len(pcm16k) // n
    if not frames:
        return pcm16k[:0]
    rms = np.sqrt(np.mean(pcm16k[: frames * n].reshape(frames, n) ** 2, axis=1))
    if rms.max() == 0:
        return pcm16k[:0]
    live = np.flatnonzero(rms >= rms.max() * 10 ** (floor_db / 20))
    pad = int(pad_s * 16000)
    return pcm16k[max(live[0] * n - pad, 0) : (live[-1] + 1) * n + pad]


def fbank(pcm16k: np.ndarray) -> np.ndarray:
    o = knf.FbankOptions()
    o.frame_opts.dither = 0.0
    o.frame_opts.samp_freq = 16000
    o.mel_opts.num_bins = 80
    f = knf.OnlineFbank(o)
    f.accept_waveform(16000, (pcm16k * 32768).tolist())
    f.input_finished()
    m = np.stack([f.get_frame(i) for i in range(f.num_frames_ready)])
    return (m - m.mean(0, keepdims=True))[None].astype(np.float32)
