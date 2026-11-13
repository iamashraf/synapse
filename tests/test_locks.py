"""Each uv.lock is up to date with its pyproject.toml, and each image lock is an unedited export of its uv.lock."""
import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
PROJECTS = [ROOT, ROOT / "deploy" / "stt", ROOT / "deploy" / "tts"]
IMAGE_LOCKS = {ROOT: ROOT / "deploy" / "requirements.lock", ROOT / "deploy" / "tts": ROOT / "deploy" / "tts" / "requirements.lock"}
# The command that writes the image locks (see deploy/manifest.toml); its header records it, so the bytes must match.
EXPORT = ["export", "--locked", "--no-dev", "--no-emit-project", "--format", "requirements-txt"]
# offline: the check reads only the lock and uv's cache; never fetch an interpreter
ENV = {**os.environ, "UV_OFFLINE": "1", "UV_PYTHON_DOWNLOADS": "never"}


def uv(project: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["uv", *args], cwd=project, env=ENV, capture_output=True, text=True, timeout=120)


@pytest.mark.parametrize("project", PROJECTS, ids=["root", "stt", "tts"])
def test_uv_lock_is_up_to_date(project: Path) -> None:
    assert (project / "uv.lock").is_file(), f"no uv.lock in {project}"
    r = uv(project, "lock", "--check")
    assert r.returncode == 0, r.stderr


@pytest.mark.parametrize("project", list(IMAGE_LOCKS), ids=["root", "tts"])
def test_image_lock_is_a_fresh_export(project: Path) -> None:
    r = uv(project, *EXPORT)
    assert r.returncode == 0, r.stderr
    assert IMAGE_LOCKS[project].read_text() == r.stdout, f"{IMAGE_LOCKS[project]} differs from a fresh uv export"
