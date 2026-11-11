"""Offline voiceprint spike: WeSpeaker ResNet34-LM (ONNX) on Kokoro voices, clean vs Opus.
Synthetic voices only: this does NOT measure anti-spoofing or real-world accuracy."""
import io, json, time, hashlib, itertools, statistics, urllib.request, wave
from pathlib import Path
import numpy as np, av, onnxruntime as ort, kaldi_native_fbank as knf

ROOT = Path(__file__).resolve().parents[2] / "results" / "voiceprint"
MODEL = ROOT / "dl" / "voxceleb_resnet34_LM.onnx"
TTS = "http://127.0.0.1:8712/v1/audio/speech"
VOICES = ["af_heart", "af_bella", "am_adam", "am_michael", "bf_emma", "bf_isabella", "bm_george", "bm_lewis"]
SENTS = [
    "My customer I D is four seven two nine one eight, please.",
    "Hello, I lost my debit card yesterday evening on the train.",
    "Please freeze my card right now so nobody can use it.",
    "Yes, freeze it, and then tell me when it is done.",
    "My appointment was moved to the fourteenth of March this year.",
    "The weather has been lovely, so I walked to the bank today.",
    "I would like to know if any payments went out this morning.",
    "Thank you for your help, I will wait for the new card to arrive.",
]
N_ENROL = 3

def tts(voice, text):
    req = urllib.request.Request(TTS, json.dumps({"model": "kokoro", "input": text, "voice": voice,
                                 "response_format": "wav"}).encode(), {"Content-Type": "application/json"})
    return urllib.request.urlopen(req, timeout=60).read()

def load_wav(b):
    with wave.open(io.BytesIO(b)) as w:
        assert w.getsampwidth() == 2 and w.getnchannels() == 1
        return np.frombuffer(w.readframes(w.getnframes()), np.int16).astype(np.float32) / 32768, w.getframerate()

def resample(x, sr_in, sr_out):
    if sr_in == sr_out: return x
    rs = av.AudioResampler(format="flt", layout="mono", rate=sr_out)
    f = av.AudioFrame.from_ndarray(x[None, :].astype(np.float32), format="flt", layout="mono"); f.sample_rate = sr_in
    out = [np.asarray(g.to_ndarray()).reshape(-1) for g in rs.resample(f) + rs.resample(None)]
    return np.concatenate(out)

def opus_rt(x, sr, kbps=24):
    """Encode mono 48 kHz Opus at kbps, decode, return (audio, 48000)."""
    x48 = resample(x, sr, 48000)
    buf = io.BytesIO()
    with av.open(buf, "w", format="ogg") as c:
        st = c.add_stream("libopus", rate=48000, layout="mono"); st.bit_rate = kbps * 1000
        pcm = (np.clip(x48, -1, 1) * 32767).astype(np.int16)
        for i in range(0, len(pcm) - 959, 960):
            f = av.AudioFrame.from_ndarray(pcm[None, i:i + 960], format="s16", layout="mono"); f.sample_rate = 48000; f.pts = i
            c.mux(st.encode(f))
        c.mux(st.encode(None))
    buf.seek(0)
    with av.open(buf) as c:
        y = np.concatenate([np.asarray(f.to_ndarray(), np.float32).reshape(-1) for f in c.decode(audio=0)])
    return y / 32768 if y.dtype != np.float32 or np.abs(y).max() > 1.5 else y, 48000

def add_noise(x, snr_db, rng):
    n = rng.standard_normal(len(x)).astype(np.float32)
    n *= np.sqrt(np.mean(x ** 2) / 10 ** (snr_db / 10)) / np.sqrt(np.mean(n ** 2))
    return x + n

class Embedder:
    def __init__(self):
        t = time.perf_counter()
        self.s = ort.InferenceSession(str(MODEL), providers=["CPUExecutionProvider"])
        self.inp = self.s.get_inputs()[0].name
        self.load_s = time.perf_counter() - t
    def fbank(self, w16):
        o = knf.FbankOptions(); o.frame_opts.dither = 0.0; o.frame_opts.samp_freq = 16000; o.mel_opts.num_bins = 80
        f = knf.OnlineFbank(o); f.accept_waveform(16000, (w16 * 32768).tolist()); f.input_finished()
        m = np.stack([f.get_frame(i) for i in range(f.num_frames_ready)])
        return (m - m.mean(0, keepdims=True))[None].astype(np.float32)
    def __call__(self, w16):
        e = self.s.run(None, {self.inp: self.fbank(w16)})[0][0]
        return e / np.linalg.norm(e)

def eer_and_thr(gen, imp):
    best = None
    for t in np.unique(np.concatenate([gen, imp])):
        far, frr = float(np.mean(imp >= t)), float(np.mean(gen < t))
        if best is None or abs(far - frr) < best[0]: best = (abs(far - frr), (far + frr) / 2, float(t))
    return best[1], best[2]

def stats(a): return f"n={len(a):3d} mean={a.mean():.3f} min={a.min():.3f} max={a.max():.3f}"

def main():
    ROOT.mkdir(parents=True, exist_ok=True); (ROOT / "audio").mkdir(exist_ok=True)
    audio, hashes = {}, {}
    for v in VOICES:
        for i, s in enumerate(SENTS):
            p = ROOT / "audio" / f"{v}_{i}.wav"
            if not p.exists(): p.write_bytes(tts(v, s))
            audio[v, i] = load_wav(p.read_bytes())
        hashes[v] = hashlib.md5((ROOT / "audio" / f"{v}_0.wav").read_bytes()).hexdigest()
    assert len(set(hashes.values())) == len(VOICES), f"voices fall back to default: {hashes}"
    durs = [len(x) / sr for x, sr in audio.values()]
    print(f"audio: {len(VOICES)} voices x {len(SENTS)} sentences, dur min/mean/max {min(durs):.1f}/{np.mean(durs):.1f}/{max(durs):.1f}s, sr={set(sr for _, sr in audio.values())}")
    emb = Embedder(); rng = np.random.default_rng(0)
    t = time.perf_counter(); emb(resample(audio[VOICES[0], 0][0], 24000, 16000)); print(f"model load {emb.load_s*1000:.0f} ms, first embedding {(time.perf_counter()-t)*1000:.0f} ms")

    conds = {
        "clean24": lambda x, sr: resample(x, sr, 16000),
        "16k": lambda x, sr: resample(np.round(resample(x, sr, 16000) * 32767) / 32767, 16000, 16000),
        "opus24k": lambda x, sr: resample(*opus_rt(x, sr)[:1], 48000, 16000),
        "noise20+opus": lambda x, sr: resample(opus_rt(add_noise(x, 20, rng), sr)[0], 48000, 16000),
    }
    cache = {c: {k: f(*audio[k]) for k in audio} for c, f in conds.items() for f in [conds[c]]}
    E = {c: {k: emb(w) for k, w in cache[c].items()} for c in conds}
    def template(c, v):
        m = np.mean([E[c][v, i] for i in range(N_ENROL)], 0); return m / np.linalg.norm(m)
    tests = [i for i in range(N_ENROL, len(SENTS))]
    print("\n== Scores (cosine). enrol cond -> test cond ==")
    res = {}
    for enrol_c, test_c in [(c, c) for c in conds] + [("clean24", c) for c in ("opus24k", "noise20+opus")]:
        T = {v: template(enrol_c, v) for v in VOICES}
        gen = np.array([T[v] @ E[test_c][v, i] for v in VOICES for i in tests])
        imp = np.array([T[v] @ E[test_c][u, i] for v in VOICES for u in VOICES if u != v for i in tests])
        eer, thr = eer_and_thr(gen, imp); res[enrol_c, test_c] = (gen, imp)
        print(f"{enrol_c:8s}->{test_c:13s} genuine {stats(gen)} | impostor {stats(imp)} | EER={eer*100:.2f}% thr={thr:.3f}")
        print("    " + "  ".join(f"t={t_:.2f}:FAR={np.mean(imp>=t_)*100:.1f}%/FRR={np.mean(gen<t_)*100:.1f}%" for t_ in (0.3, 0.4, 0.5, 0.6, 0.7)))
    # worst-case separation: min genuine vs max impostor
    for k, (g, i_) in res.items(): print(f"margin {k}: min genuine - max impostor = {g.min()-i_.max():+.3f}")

    print("\n== REPLAY (spoofing demo: exact enrolled audio presented as test; passes by design) ==")
    for c in ("clean24", "opus24k"):
        T = {v: template("clean24", v) for v in VOICES}
        same = np.array([T[v] @ E["clean24"][v, i] for v in VOICES for i in range(N_ENROL)]) if c == "clean24" else \
               np.array([T[v] @ E["opus24k"][v, i] for v in VOICES for i in range(N_ENROL)])
        print(f"replay of enrolled wav ({'as is' if c=='clean24' else 're-encoded Opus'}) vs clean template: {stats(same)}")

    print("\n== Closest impostor pairs (mean score, enrol cond clean24, test clean24 and opus24k) ==")
    for tc in ("clean24", "opus24k"):
        T = {v: template("clean24", v) for v in VOICES}
        pairs = sorted(((np.mean([T[v] @ E[tc][u, i] for i in tests]), v, u) for v in VOICES for u in VOICES if u != v), reverse=True)[:3]
        print(tc, [(f"{v}<-{u}", round(float(s), 3)) for s, v, u in pairs])
        mx = max((T[v] @ E[tc][u, i], v, u, i) for v in VOICES for u in VOICES if u != v for i in tests)
        print("   max single impostor trial:", round(float(mx[0]), 3), mx[1], mx[2])

    print("\n== Clip length (enrol on full clean, test = first N s of test utterances) ==")
    for tc in ("clean24", "opus24k"):
        T = {v: template("clean24", v) for v in VOICES}
        for sec in (0.5, 1.0, 1.5, 2.0, 3.0):
            n = int(sec * 16000)
            e = {(v, i): emb(cache[tc][v, i][:n]) for v in VOICES for i in tests}
            g = np.array([T[v] @ e[v, i] for v in VOICES for i in tests])
            im = np.array([T[v] @ e[u, i] for v in VOICES for u in VOICES if u != v for i in tests])
            eer, thr = eer_and_thr(g, im)
            print(f"{tc:8s} {sec:3.1f}s genuine mean={g.mean():.3f} min={g.min():.3f} | impostor mean={im.mean():.3f} max={im.max():.3f} | EER={eer*100:.2f}% thr={thr:.3f}")

    print("\n== Latency, 3 s clip ==")
    w = cache["clean24"][VOICES[0], 0][:48000]; f = emb.fbank(w)
    for name, fn in (("fbank+onnx", lambda: emb(w)), ("onnx only", lambda: emb.s.run(None, {emb.inp: f}))):
        ts = []
        for _ in range(30):
            t0 = time.perf_counter(); fn(); ts.append((time.perf_counter() - t0) * 1000)
        print(f"{name}: median {statistics.median(ts):.1f} ms, min {min(ts):.1f}, max {max(ts):.1f} (n=30)")

if __name__ == "__main__":
    main()
