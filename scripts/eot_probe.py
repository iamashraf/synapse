"""Offline end-of-turn probe: the local turn detector's probability that the caller has finished, per speech fragment.

The worker's detector is livekit `inference.TurnDetector(version="v1-mini")` (synapse/workers/agent.py). It scores
audio, not text: the last 1.2 s of 16 kHz PCM, taken once 0.2 s of silence follows the speech
(agents eot/base.py MIN_SILENCE_DURATION_MS, transports.py _CLIENT_BUFFER_SECONDS). Below the English "unlikely"
threshold the session waits the endpointing max delay (2.5 s) before it ends the turn; at or above it, the min delay.

No stack, no model call, no network: the weights are compiled into livekit-local-inference. Fragments are spoken by
macOS `say` (offline) unless WAV files are given; the demo's Kokoro voice can score differently, so run the real WAVs
(DEMO_SET=turns scripts/demo_caller_wavs.sh) through `--wav` before trusting a borderline score.

Usage: .venv/bin/python scripts/eot_probe.py [--voice Samantha] [--wav FILE ...]
"""
import argparse
import subprocess
import sys
import tempfile
from pathlib import Path

import numpy as np

RATE = 16000
TAIL_SILENCE_S = 0.2  # the silence the library waits for before it asks the detector
QUIET = 300  # int16 level under which a sample is trailing silence (TTS tails are near zero)

# (scene, text): the parts before each pause of the turn-detection demo scenes (e2e/demo/talk-like-a-person.spec.mjs,
# scripts/demo_caller_wavs.sh, spec 2026-12-02-turn-detection-demo.md section 3), then finished sentences as controls
FRAGMENTS = [
    ("TT01 pause-a", "Hi, I would like to ask about"),
    ("a: card, cut", "I want to freeze my card ending"),
    ("a: card, cut", "I want to freeze my card ending four four"),
    ("a: card, cut", "I want to freeze my card ending four four four"),
    ("e: hesitant", "Um, so, uh"),
    ("e: hesitant", "Um, so, uh, I think I lost, er,"),
    ("control", "Hi, I would like to ask about your branch opening hours."),
    ("control", "I want to freeze my card ending four four four two."),
    ("control", "Um, so, uh, I think I lost, er, my card."),
    ("control", "No, that's all, thanks."),
]


def window(pcm: np.ndarray, max_samples: int, rate: int = RATE) -> np.ndarray:
    """What the detector sees: the speech with its trailing silence trimmed, 0.2 s of silence after it, the last
    `max_samples` of that."""
    loud = np.flatnonzero(np.abs(pcm.astype(np.int32)) > QUIET)
    speech = pcm[: loud[-1] + 1] if loud.size else pcm[:0]
    padded = np.concatenate([speech, np.zeros(int(TAIL_SILENCE_S * rate), np.int16)])
    return padded[-max_samples:]


def load(path: Path) -> np.ndarray:
    """Any audio file as 16 kHz mono int16, through ffmpeg."""
    raw = subprocess.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-i", str(path), "-f", "s16le", "-ac", "1",
                          "-ar", str(RATE), "-"], check=True, capture_output=True).stdout
    return np.frombuffer(raw, np.int16)


def spoken(text: str, voice: str, tmp: Path) -> np.ndarray:
    out = tmp / "line.aiff"
    subprocess.run(["say", "-v", voice, "-o", str(out), text], check=True)
    return load(out)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--voice", default="Samantha", help="macOS say voice for the built-in fragments")
    ap.add_argument("--wav", nargs="*", type=Path, help="score these audio files instead of the built-in fragments")
    a = ap.parse_args()

    from livekit.agents.inference.eot.languages import LOCAL_LANGUAGES
    from livekit.local_inference import EOT, EOT_MAX_SAMPLES

    threshold = LOCAL_LANGUAGES["en"]
    eot = EOT()
    print(f"turn-detector-v1-mini, English unlikely threshold {threshold}: below it the turn waits the max delay")
    print(f"{'scene':<14} {'P(done)':>8}  {'verdict':<8} fragment")
    with tempfile.TemporaryDirectory() as d:
        rows = [(p.name, p.name, load(p)) for p in a.wav] if a.wav else \
               [(scene, text, spoken(text, a.voice, Path(d))) for scene, text in FRAGMENTS]
        for scene, label, pcm in rows:
            p = eot.predict(window(pcm, EOT_MAX_SAMPLES))
            print(f"{scene:<14} {p:8.3f}  {'waits' if p < threshold else 'ends':<8} {label}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
