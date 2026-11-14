"""Offline micro-benchmark: load the pinned Parakeet weights from models/ and time whole-clip transcription.

Run with the speech venv's python (mlx-audio installed): `.venv-stt/bin/python scripts/bench_parakeet.py <clip.wav> [model_dir]`.
Network off (HF_HUB_OFFLINE); reads the three manifest files only; prints timings and the text of a fake clip."""
import os
import sys
import time
from pathlib import Path

os.environ["HF_HUB_OFFLINE"] = "1"
os.environ["TRANSFORMERS_OFFLINE"] = "1"

import mlx.core as mx  # noqa: E402
from mlx_audio.stt import load  # noqa: E402
from mlx_audio.stt.utils import load_audio  # noqa: E402


def main(clip: str, model_dir: str) -> int:
    t = time.perf_counter()
    model = load(model_dir)
    print(f"load {time.perf_counter() - t:.2f} s")
    audio = load_audio(clip, 16000)
    secs = len(audio) / 16000
    model.generate(audio[: 16000])  # warm-up, discarded
    for frac in (0.5, 0.75, 1.0):
        part = audio[: int(len(audio) * frac)]
        times = []
        for _ in range(6):  # the first call at a new length is slow (shape warm-up); report each
            t = time.perf_counter()
            r = model.generate(part)
            times.append(time.perf_counter() - t)
        print(f"audio {len(part) / 16000:.2f} s: " + " ".join(f"{x:.3f}" for x in times) + f" s -> {r.text!r}")
    return 0


if __name__ == "__main__":
    if len(sys.argv) < 2:
        raise SystemExit("usage: bench_parakeet.py <clip.wav> [model_dir]")
    sys.exit(main(sys.argv[1], sys.argv[2] if len(sys.argv) > 2 else str(Path(__file__).resolve().parent.parent / "models" / "parakeet-tdt-0.6b-v3")))
