import os
import subprocess
import sys
from pathlib import Path

import pytest

from scripts import check_stt_offline as c

SCRIPT = Path(c.__file__)


def test_arguments_need_a_model_dir_and_a_clip():
    a = c.parse_args(["--model-dir", "/m", "--clip", "/c.wav"])
    assert (a.model_dir, a.clip) == ("/m", "/c.wav")
    with pytest.raises(SystemExit):
        c.parse_args(["--model-dir", "/m"])


def test_a_missing_folder_or_clip_exits_2_with_a_message(tmp_path, capsys):
    clip = tmp_path / "c.wav"; clip.write_bytes(b"x")
    assert c.main(["--model-dir", str(tmp_path / "gone"), "--clip", str(clip)]) == 2
    assert "model folder" in capsys.readouterr().out
    assert c.main(["--model-dir", str(tmp_path), "--clip", str(tmp_path / "gone.wav")]) == 2
    assert "clip" in capsys.readouterr().out


def test_a_download_in_the_log_is_recognised():
    assert c.downloaded("Downloading model.safetensors: 100%|####| 2.5G/2.5G")
    assert not c.downloaded("INFO: Uvicorn running\nOSError: offline mode, file not found")


def test_the_real_offline_proof(tmp_path):
    names = ("SYNAPSE_STT_PYTHON", "SYNAPSE_STT_MODEL_DIR", "SYNAPSE_STT_CLIP")
    if missing := [n for n in names if not os.environ.get(n)]:
        pytest.skip(f"needs the speech venv and the 2.5 GB weights: set {', '.join(missing)}")
    r = subprocess.run([os.environ[names[0]], str(SCRIPT), "--model-dir", os.environ[names[1]], "--clip", os.environ[names[2]]],
                       capture_output=True, text=True, timeout=300)
    assert r.returncode == 0, r.stdout + r.stderr
