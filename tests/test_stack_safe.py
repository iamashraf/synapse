"""stack.sh up is additive: a partly-up stack is completed, never torn down; down needs STACK_CONFIRM_DESTROY=1."""
import os
import re
import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.usefixtures("operator_shell")  # runs the operator scripts

STACK = Path(__file__).resolve().parents[1] / "scripts" / "stack.sh"
TEXT = STACK.read_text()
DESTRUCTIVE = re.compile(r"\b(compose\s+(down|rm|stop|kill)|podman\s+(rm|stop|kill|container\s+rm)|volume\s+rm)\b")


def fn(name, end):
    return TEXT[TEXT.index(name + "() {"):TEXT.index(end)]


def test_up_studio_and_the_rest_never_tear_down():
    safe = TEXT.replace(fn("down", "status() {"), "")
    sidecar = 'command podman rm -f "synapse-$side-1" >/dev/null ||'  # $side is only console-tls or livekit-tls (test_stack_setup_cmds.py)
    assert safe.count(sidecar) == 1 and sidecar in fn("recreate", "recreate_up() {")
    safe = safe.replace(sidecar, "")
    flows_undo = 'command podman volume rm "${P}_flows" >/dev/null 2>&1;'  # drops the volume seed_flows_volume created a line before, when its seed copy fails
    assert safe.count(flows_undo) == 1
    safe = safe.replace(flows_undo, "")
    assert not DESTRUCTIVE.search(safe), DESTRUCTIVE.search(safe)
    assert "compose --profile studio-assistant down" in fn("down", "status() {")


def test_partial_up_is_additive():
    up = fn("up", "seed_langfuse_viewer() {")
    assert "--no-recreate" in up and "partial=1" in up
    assert "[ \"$partial\" = 1 ]" in up


def fake_podman(tmp_path):
    b = tmp_path / "bin"
    b.mkdir()
    (b / "podman").write_text(f'#!/bin/sh\necho "$*" >> "{tmp_path}/podman.log"\n')
    (b / "podman").chmod(0o755)
    return {**os.environ, "PATH": f"{b}:{os.environ['PATH']}", "STACK_CONFIRM_DESTROY": ""}


def test_down_refuses_without_the_flag(tmp_path):
    env = fake_podman(tmp_path)
    for cmd in (["down"],):
        r = subprocess.run(["sh", str(STACK), *cmd], capture_output=True, text=True, timeout=30, env=env)
        assert r.returncode != 0 and "STACK_CONFIRM_DESTROY=1" in r.stderr
    assert not (tmp_path / "podman.log").exists()


def test_gate_sits_before_any_work_in_the_dispatch():
    assert re.search(r"^  down\) confirm_destroy down;", TEXT, re.M)
