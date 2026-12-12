"""Makes the word-error clips (16 kHz mono int16 WAV) from scripts/wer_refs.json into results/wer/ (git-ignored).

Run from the repo root: `.venv/bin/python scripts/wer_set.py`. macOS `say` + `afconvert` only; the kokoro tier is
made only if kokoro_onnx is importable (nothing is installed). Deterministic given SEED.

`--clips DIR` makes the manifest from your own recordings instead: DIR holds one 16 kHz mono WAV per item id
(`card_last4-01.wav`), they are checked and copied in as the `owner-voice` tier, and the other tiers are not made."""
import argparse
import importlib.util
import json
import shutil
import subprocess
import sys
import tempfile
import wave
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "results" / "wer"
SR = 16000
SEED = 20260513
VOICES = ["Samantha", "Daniel", "Karen", "Moira", "Rishi", "Tessa"]


def read_wav(path) -> np.ndarray:
    with wave.open(str(path)) as w:
        if w.getframerate() != SR or w.getnchannels() != 1:
            raise ValueError(f"{path}: need mono {SR} Hz")
        return np.frombuffer(w.readframes(w.getnframes()), np.int16).astype(np.float32) / 32768


def write_wav(path, x: np.ndarray) -> None:
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1), w.setsampwidth(2), w.setframerate(SR)
        w.writeframes((np.clip(x, -1, 1) * 32767).astype(np.int16).tobytes())


def cut_call(x, rng):
    """Drop the first and last 100-300 ms, the way the call cuts an utterance."""
    head, tail = (int(rng.integers(int(0.1 * SR), int(0.3 * SR) + 1)) for _ in range(2))
    return x[head: max(head + SR // 10, len(x) - tail)]


def after_silence(x):
    return np.concatenate([np.zeros(int(1.5 * SR), np.float32), x])


def _resample(x, factor):  # new length = len(x) / factor, linear interpolation
    n = max(1, int(len(x) / factor))
    return np.interp(np.linspace(0, len(x) - 1, n), np.arange(len(x)), x).astype(np.float32)


def degrade(x, rng):
    """8 kHz phone band (resample down and back), speed 0.9x or 1.15x, white noise at about 25 dB SNR."""
    lp = np.convolve(x, [0.5, 0.5], mode="same")  # crude low-pass before decimation
    y = np.interp(np.arange(len(x)), np.arange(0, len(x), 2), lp[::2]).astype(np.float32)
    y = _resample(y, rng.choice([0.9, 1.15]))
    noise = rng.standard_normal(len(y)).astype(np.float32)
    y = y + noise * np.sqrt(np.mean(y ** 2) / 10 ** 2.5) if y.any() else y
    return np.clip(y, -1, 1)


def derive(items, clean, seed=SEED):
    """From clean clips make [(tier, clip name, item id, audio)] for the degraded and call-cut tiers."""
    out = []
    rng = np.random.default_rng(seed)
    for it in items:
        out.append(("say-degraded", it["id"], it["id"], degrade(clean[it["id"]], rng)))
    rng = np.random.default_rng(seed + 1)
    for it in items:
        out.append(("call-cut", it["id"], it["id"], cut_call(clean[it["id"]], rng)))
        if len(it["ref_words"]) <= 3:  # a short utterance right after 1.5 s of silence
            out.append(("call-cut", it["id"] + "-sil", it["id"], after_silence(clean[it["id"]])))
    return out


def say_clip(voice, text, dest):
    with tempfile.TemporaryDirectory() as d:
        aiff = Path(d) / "x.aiff"
        subprocess.run(["say", "-v", voice, "-o", str(aiff), "--", text], check=True)
        Path(dest).parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(["afconvert", "-f", "WAVE", "-d", "LEI16@16000", "-c", "1", str(aiff), str(dest)], check=True)


def have_kokoro():
    return importlib.util.find_spec("kokoro_onnx") is not None


def kokoro_tier(items, models):
    if not have_kokoro():
        return []
    from kokoro_onnx import Kokoro
    k = Kokoro(str(models / "kokoro-v1.0.onnx"), str(models / "voices-v1.0.bin"))
    res = []
    for it in items:
        s, sr = k.create(it["say_text"], voice="af_heart", speed=1.0, lang="en-us")
        res.append(("kokoro-clean", it["id"], it["id"], _resample(np.asarray(s, np.float32), sr / SR)))
    return res


def owner_tier(items, clips_dir):
    """Manifest rows for DIR/<item id>.wav; a file that is no item, or not 16 kHz mono, stops the run (read_wav checks the format)."""
    ids = {it["id"] for it in items}
    rows = []
    for f in sorted(Path(clips_dir).glob("*.wav")):
        if f.stem not in ids:
            raise SystemExit(f"{f.name}: not an item id in wer_refs.json")
        read_wav(f)
        p = OUT / "clips" / "owner-voice" / f.name
        p.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(f, p)
        rows.append({"clip": str(p.relative_to(OUT)), "item": f.stem, "tier": "owner-voice"})
    if not rows:
        raise SystemExit(f"no .wav files in {clips_dir}")
    return rows


def main(clips=None):
    items = json.loads((ROOT / "scripts" / "wer_refs.json").read_text())
    if clips:
        OUT.mkdir(parents=True, exist_ok=True)
        manifest = owner_tier(items, clips)
        (OUT / "manifest.json").write_text(json.dumps(manifest, indent=1))
        print(f"owner-voice: {len(manifest)} clips")
        return
    manifest, clean = [], {}
    for k, it in enumerate(items):
        voice = VOICES[k % len(VOICES)]
        p = OUT / "clips" / "say-clean" / f"{it['id']}.wav"
        say_clip(voice, it["say_text"], p)
        clean[it["id"]] = read_wav(p)
        manifest.append({"clip": str(p.relative_to(OUT)), "item": it["id"], "tier": "say-clean", "voice": voice})
    extra = derive(items, clean)
    ko = kokoro_tier(items, ROOT / "models")
    if not ko:
        print("kokoro-clean tier skipped: kokoro_onnx is not importable", file=sys.stderr)
    for tier, name, item_id, audio in extra + ko:
        p = OUT / "clips" / tier / f"{name}.wav"
        write_wav(p, audio)
        manifest.append({"clip": str(p.relative_to(OUT)), "item": item_id, "tier": tier})
    (OUT / "manifest.json").write_text(json.dumps(manifest, indent=1))
    for t in sorted({m["tier"] for m in manifest}):
        fs = [OUT / m["clip"] for m in manifest if m["tier"] == t]
        print(f"{t}: {len(fs)} clips, {sum(f.stat().st_size for f in fs) / 1e6:.1f} MB")
    print(f"total {len(manifest)} clips")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(allow_abbrev=False)
    ap.add_argument("--clips", metavar="DIR", help="score your own recordings (one WAV per item id) instead of making the synthetic tiers")
    main(ap.parse_args().clips)
