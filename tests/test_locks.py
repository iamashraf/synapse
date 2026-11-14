"""Each uv.lock is up to date with its pyproject.toml, and each image lock is an unedited export of its uv.lock."""
import os
import subprocess
import tomllib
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


def test_uv_version_is_pinned_in_every_project() -> None:
    for project in PROJECTS:
        uv_cfg = tomllib.loads((project / "pyproject.toml").read_text())["tool"]["uv"]
        assert uv_cfg.get("required-version") == "==0.13.5", project


def test_stt_build_dependencies_are_hash_checked() -> None:
    # the tampered-hash sync itself needs the network; its output is saved evidence (task 7 report)
    stt = ROOT / "deploy" / "stt"
    uv_cfg = tomllib.loads((stt / "pyproject.toml").read_text())["tool"]["uv"]
    assert uv_cfg.get("require-build-hashes") is True
    assert "build-dependency-hashes" in uv_cfg.get("preview-features", [])
    assert any(c.startswith("setuptools==") for c in uv_cfg.get("build-constraint-dependencies", []))
    lock = tomllib.loads((stt / "uv.lock").read_text())
    pinned = uv_cfg["build-constraint-dependencies"][0].split("==")[1]
    setuptools = [p for p in lock["package"] if p["name"] == "setuptools" and p["version"] == pinned]
    assert setuptools, "setuptools build pin is not in uv.lock"
    hashes = [w["hash"] for w in setuptools[0].get("wheels", [])] + [setuptools[0].get("sdist", {}).get("hash", "")]
    assert any(h.startswith("sha256:") for h in hashes)


def test_langgraph_lock_is_a_fresh_export() -> None:
    r = uv(ROOT, "export", "--locked", "--only-group", "langgraph", "--no-emit-project", "--format", "requirements-txt")
    assert r.returncode == 0, r.stderr
    assert (ROOT / "deploy" / "requirements-langgraph.lock").read_text() == r.stdout
