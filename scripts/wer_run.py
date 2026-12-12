"""Runs the results/wer clips through one model in process, offline, and writes results/wer/hyp-<model>.json.

`<repo>/.venv-stt/bin/python scripts/wer_run.py parakeet|whisper|small`. One warm-up per model;
decode time per clip in ms. Not the server path: the model is loaded directly with mlx_audio.stt.load."""
import json
import os
import sys
import time
from pathlib import Path

os.environ["HF_HUB_OFFLINE"] = "1"
os.environ["TRANSFORMERS_OFFLINE"] = "1"

from mlx_audio.stt import load  # noqa: E402
from mlx_audio.stt.utils import load_audio  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "results" / "wer"
MODELS = {"parakeet": str(ROOT / "models" / "parakeet-tdt-0.6b-v3"),
          "whisper": "mlx-community/whisper-large-v3-turbo-asr-fp16",
          "small": "mlx-community/whisper-small-mlx"}


def main(name: str) -> None:
    model = load(MODELS[name])
    manifest = json.loads((OUT / "manifest.json").read_text())
    model.generate(load_audio(str(OUT / manifest[0]["clip"]), 16000))  # warm-up, discarded
    rows = []
    for m in manifest:
        audio = load_audio(str(OUT / m["clip"]), 16000)
        t = time.perf_counter()
        text = model.generate(audio).text
        rows.append({**m, "text": text, "ms": (time.perf_counter() - t) * 1000})
    (OUT / f"hyp-{name}.json").write_text(json.dumps(rows, indent=1))
    print(f"{name}: {len(rows)} clips")


if __name__ == "__main__":
    if sys.argv[1:2] and sys.argv[1] in MODELS:
        main(sys.argv[1])
    else:
        sys.exit(f"usage: wer_run.py {'|'.join(MODELS)}")
