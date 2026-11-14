"""Time to first audio: Kokoro create() (whole utterance) against create_stream() (first batch), for three lengths.

Needs kokoro_onnx importable and models/kokoro-v1.0.onnx + voices-v1.0.bin. Installs and downloads nothing: without them it
exits with code 2."""
import asyncio
import sys
import time
from pathlib import Path

MODELS = Path(__file__).resolve().parent.parent / "models"
TEXTS = {
    "short": "Your card is frozen.",
    "medium": "I have frozen the card ending in one one one one, and a replacement will arrive in about five working days.",
    "long": "I have frozen the card ending in one one one one. A replacement will arrive in about five working days, "
            "and any pending payments will still go through. Is there anything else I can help you with today?",
}


async def first_batch(kokoro, text: str) -> float:
    start = time.perf_counter()
    async for _ in kokoro.create_stream(text, voice="af_heart", speed=1.0, lang="en-us"):
        return time.perf_counter() - start
    return float("nan")


def main() -> int:
    try:
        from kokoro_onnx import Kokoro
    except ImportError:
        print("kokoro_onnx is not importable in this interpreter; install nothing here, run it where it is available", file=sys.stderr)
        return 2
    files = [MODELS / "kokoro-v1.0.onnx", MODELS / "voices-v1.0.bin"]
    if missing := [f.name for f in files if not f.exists()]:
        print(f"missing in {MODELS}: {', '.join(missing)}", file=sys.stderr)
        return 2
    kokoro = Kokoro(*map(str, files))
    kokoro.create("warm up", voice="af_heart", speed=1.0, lang="en-us")
    print(f"{'text':8} {'chars':>5} {'create() s':>11} {'first batch s':>14}")
    for name, text in TEXTS.items():
        t = time.perf_counter()
        kokoro.create(text, voice="af_heart", speed=1.0, lang="en-us")
        whole = time.perf_counter() - t
        print(f"{name:8} {len(text):5} {whole:11.3f} {asyncio.run(first_batch(kokoro, text)):14.3f}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
