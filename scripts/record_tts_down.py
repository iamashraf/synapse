"""Record synapse/workers/audio/tts_down.wav (ADR 0062) with the stack's own Kokoro model, offline.
Usage: python scripts/record_tts_down.py <models-dir>   (needs kokoro_onnx and its espeak data; same call as deploy/tts/server.py)"""
import sys
import wave
from pathlib import Path

import numpy as np
from kokoro_onnx import Kokoro

from synapse.workers.lines import TTS_DOWN_TEXT

TTS_DOWN_WAV = Path(__file__).parent.parent / "synapse/workers/audio/tts_down.wav"  # = faults.TTS_DOWN_WAV
models = Path(sys.argv[1])
samples, rate = Kokoro(str(models / "kokoro-v1.0.onnx"), str(models / "voices-v1.0.bin")).create(
    TTS_DOWN_TEXT, voice="af_heart", speed=1.0, lang="en-us")
with wave.open(str(TTS_DOWN_WAV), "wb") as w:
    w.setnchannels(1)
    w.setsampwidth(2)
    w.setframerate(rate)
    w.writeframes((np.clip(samples, -1, 1) * 32767).astype("<i2").tobytes())
print(TTS_DOWN_WAV, len(samples) / rate, "s")
