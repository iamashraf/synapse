"""scripts/demo_narration.sh takes its narrator from demos/narration.lock.json only: any NARRATOR_* override is refused before podman runs,
and the lock's tts pins match what the tts image is built from."""
import json
import os
import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "demo_narration.sh"
LOCK = json.loads((ROOT / "demos" / "narration.lock.json").read_text())


def run(tmp_path, **env):
    """The script with a podman shim that only records being called."""
    shim = tmp_path / "bin"
    shim.mkdir(exist_ok=True)
    (shim / "podman").write_text(f"#!/bin/sh\necho called > {tmp_path}/podman-called\nexit 99\n")
    (shim / "podman").chmod(0o755)
    base = {k: v for k, v in os.environ.items() if not k.startswith("NARRATOR_")}
    e = {**base, "PATH": f"{shim}:{base['PATH']}", "DEMO_OUT": str(tmp_path / "out"), **env}
    return subprocess.run(["sh", str(SCRIPT), "build-a-graph-flow"], capture_output=True, text=True, env=e, cwd=ROOT)


@pytest.mark.parametrize("var", ["NARRATOR_VOICE", "NARRATOR_SPEED", "NARRATOR_ENGINE", "NARRATOR_ANYTHING"])
def test_any_narrator_override_is_refused_before_podman(tmp_path, var):
    r = run(tmp_path, **{var: "x"})
    assert r.returncode == 2
    assert var in r.stderr and "narration.lock.json" in r.stderr
    assert not (tmp_path / "podman-called").exists()
    assert not (tmp_path / "out").exists()


def test_without_overrides_it_goes_to_the_tts_service(tmp_path):
    r = run(tmp_path)
    assert r.returncode != 0
    assert (tmp_path / "podman-called").exists()
    assert "orpheus" not in (r.stdout + r.stderr).lower()


def test_lock_is_kokoro_af_heart_and_pins_the_shipped_model():
    assert (LOCK["engine"], LOCK["voice"]) == ("kokoro", "af_heart")
    assert 0.5 <= LOCK["speed"] <= 1.0
    manifest = (ROOT / "deploy" / "manifest.toml").read_text()
    for k in ("model", "voices"):
        pin = LOCK["tts"][k]
        assert re.search(rf'name = "{re.escape(pin["name"])}"\npath = "[^"]+"\nsha256 = "{pin["sha256"]}"', manifest), k
    assert re.search(rf"^kokoro-onnx=={re.escape(LOCK['tts']['kokoro_onnx'])} ", (ROOT / "deploy" / "tts" / "requirements.lock").read_text(), re.M)


def test_lock_loudness_and_encode_targets():
    assert LOCK["loudness"] == {"I": -16, "TP": -2, "LRA": 11}
    assert LOCK["call_audio"]["I"] == -16 and LOCK["call_audio"]["duck_db"] <= -12
    assert LOCK["encode"] == {"codec": "libopus", "bitrate": "64k", "application": "audio", "rate": 48000, "channels": 1}
    assert LOCK["encode_fallback_aac"]["bitrate"] == "128k"
    assert LOCK["asr"]["min"] == 0.95


def test_asr_score_compares_letters_and_digits_only():
    import sys
    sys.path.insert(0, str(ROOT / "scripts"))
    from narration_asr import score
    assert score("The agent presses Ready.", "the agent presses ready") == 1.0
    assert score("The agent presses Ready.", "The agent press is ready.") < 0.97
    assert score("Agent one goes Ready.", "Agent 1 goes ready.") == 1.0
    assert score("Ten thousand dollars left their account, and they do not know why.", "$10,000 left their account and they do not know why.") == 1.0
    assert score("Agent one goes Ready.", "Agent one goes steady.") < 0.95
