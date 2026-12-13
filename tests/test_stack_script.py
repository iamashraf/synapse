"""stack.sh never deletes a volume: down refuses volume flags and reset points at scripts/scratch_reset (tests/test_setup_scratch.py)."""
import os
import re
import sys
import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.usefixtures("operator_shell")  # runs the operator scripts

ROOT = Path(__file__).resolve().parents[1]
STACK = ROOT / "scripts" / "stack.sh"
TEXT = STACK.read_text()


def test_down_refuses_volume_flags_before_any_work(tmp_path):
    b = tmp_path / "bin"; b.mkdir()
    (b / "podman").write_text(f'#!/bin/sh\necho "$*" >> "{tmp_path}/podman.log"\n'); (b / "podman").chmod(0o755)
    (tmp_path / "scripts").mkdir()
    stack = tmp_path / "scripts" / "stack.sh"
    stack.write_text(TEXT)
    (tmp_path / "scripts" / "audit_verify.py").symlink_to(ROOT / "scripts" / "audit_verify.py")
    (tmp_path / ".venv").symlink_to(sys.prefix)
    env = {**os.environ, "PATH": f"{b}:{os.environ['PATH']}", "STACK_CONFIRM_DESTROY": "1"}
    for flag in ("-v", "--volumes", "-fv", "--volumes=x"):
        r = subprocess.run(["sh", str(stack), "down", flag], capture_output=True, text=True, timeout=30, env=env)
        assert r.returncode != 0 and "never removes volumes" in r.stderr
    r = subprocess.run(["sh", str(stack), "reset", "--yes", "--wipe-langfuse-instance"], capture_output=True, text=True, timeout=30, env=env, stdin=subprocess.DEVNULL)
    assert r.returncode == 64 and "scripts/scratch_reset" in r.stderr
    assert not (tmp_path / "podman.log").exists()


def test_help_warns_about_prune(tmp_path):
    r = subprocess.run(["sh", str(STACK)], capture_output=True, text=True, timeout=30)
    assert "podman volume prune" in r.stderr and "STOPPED" in r.stderr


def test_script_never_prunes_or_passes_volumes_to_compose():
    code = "\n".join(l for l in TEXT.splitlines() if not l.lstrip().startswith("#") and "echo" not in l)
    assert not re.search(r"prune|--volumes|down\s+-v", code)


def test_mtls_proof_project_is_not_the_real_stack():
    text = (ROOT / "scripts" / "prove_mtls_compose.py").read_text()
    assert re.search(r'^PROJECT = "(?!synapse")', text, re.M) and 'assert PROJECT != "synapse"' in text
