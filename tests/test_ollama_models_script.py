"""scripts/ollama_models.sh with a fake `ollama` shim on PATH."""

import os
import stat
import subprocess
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "ollama_models.sh"


def _run(tmp_path, installed, *args):
    shim = tmp_path / "ollama"
    rows = "\n".join(f"{t}  x  1 GB  now" for t in installed)
    shim.write_text(f'#!/bin/sh\n[ "$1" = list ] && {{ echo "NAME ID SIZE MODIFIED"; echo "{rows}"; exit 0; }}\nexit 1\n')
    shim.chmod(shim.stat().st_mode | stat.S_IEXEC)
    env = {**os.environ, "PATH": f"{tmp_path}:/usr/bin:/bin"}
    return subprocess.run([str(SCRIPT), *args], env=env, capture_output=True, text=True)


def test_dry_run_pulls_only_missing(tmp_path):
    r = _run(tmp_path, ["llama3.1:8b", "gpt-oss:20b"], "pull", "--dry-run")
    assert r.returncode == 0
    assert "would pull qwen3:1.7b" in r.stdout
    assert "would pull llama3.1:8b" not in r.stdout


def test_check_fails_when_required_missing(tmp_path):
    assert _run(tmp_path, ["llama3.1:8b"], "check").returncode == 1


def test_check_passes_when_required_present(tmp_path):
    r = _run(tmp_path, ["qwen3:1.7b", "llama3.1:8b", "gpt-oss:20b"], "check")
    assert r.returncode == 0


def test_no_ollama_pull_exits_zero_unless_required(tmp_path):
    env = {**os.environ, "PATH": "/usr/bin:/bin"}
    assert subprocess.run([str(SCRIPT), "pull"], env=env, capture_output=True).returncode == 0
    assert subprocess.run([str(SCRIPT), "pull", "--require"], env=env, capture_output=True).returncode == 1
