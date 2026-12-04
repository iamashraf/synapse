"""Record synapse/workers/audio/tts_down*.wav (ADR 0062), one per call voice, with the stack's own Kokoro model, offline.
Usage: python scripts/record_tts_down.py <models-dir>   (needs kokoro_onnx and its espeak data; same call as deploy/tts/server.py)"""
import sys
import wave
from pathlib import Path

import numpy as np
from kokoro_onnx import Kokoro

from synapse.workers.faults import tts_down_wav
from synapse.workers.fixed_audio import VOICES
from synapse.workers.lines import TTS_DOWN_TEXT

models = Path(sys.argv[1])
kokoro = Kokoro(str(models / "kokoro-v1.0.onnx"), str(models / "voices-v1.0.bin"))
for voice in VOICES:
    samples, rate = kokoro.create(TTS_DOWN_TEXT, voice=voice, speed=1.0, lang="en-us")
    with wave.open(str(tts_down_wav(voice)), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes((np.clip(samples, -1, 1) * 32767).astype("<i2").tobytes())
    print(tts_down_wav(voice), len(samples) / rate, "s")
