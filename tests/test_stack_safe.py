"""stack.sh up is additive: a partly-up stack is completed, never torn down; down and reset need STACK_CONFIRM_DESTROY=1."""
import os
import re
import subprocess
from pathlib import Path

STACK = Path(__file__).resolve().parents[1] / "scripts" / "stack.sh"
TEXT = STACK.read_text()
DESTRUCTIVE = re.compile(r"\b(compose\s+(down|rm|stop|kill)|podman\s+(rm|stop|kill|container\s+rm)|volume\s+rm)\b")


def fn(name, end):
    return TEXT[TEXT.index(name + "() {"):TEXT.index(end)]


def test_up_studio_and_the_rest_never_tear_down():
    # everything except the explicit down() and reset()
    safe = TEXT.replace(fn("down", "data_dir() {"), "").replace(fn("reset", "status() {"), "")
    # one named exception: recreate removes the stateless console-tls sidecar, by its exact name, and creates it again
    sidecar = "command podman rm -f synapse-console-tls-1 >/dev/null ||"
    assert safe.count(sidecar) == 1 and sidecar in fn("recreate", "recreate_up() {")
    safe = safe.replace(sidecar, "")
    assert not DESTRUCTIVE.search(safe), DESTRUCTIVE.search(safe)
    assert "compose down" in fn("down", "data_dir() {")  # the explicit path still exists


def test_partial_up_is_additive():
    up = fn("up", "seed_langfuse_viewer() {")
    assert "--no-recreate" in up and "partial=1" in up
    assert "[ \"$partial\" = 1 ]" in up  # our own containers' ports are not a stranger


def fake_podman(tmp_path):
    b = tmp_path / "bin"
    b.mkdir()
    (b / "podman").write_text(f'#!/bin/sh\necho "$*" >> "{tmp_path}/podman.log"\n')
    (b / "podman").chmod(0o755)
    return {**os.environ, "PATH": f"{b}:{os.environ['PATH']}", "STACK_CONFIRM_DESTROY": ""}


def test_down_and_reset_refuse_without_the_flag(tmp_path):
    env = fake_podman(tmp_path)
    for cmd in (["down"], ["reset", "--yes"]):
        r = subprocess.run(["sh", str(STACK), *cmd], capture_output=True, text=True, timeout=30, env=env)
        assert r.returncode != 0 and "STACK_CONFIRM_DESTROY=1" in r.stderr
    assert not (tmp_path / "podman.log").exists()  # not even podman was called


def test_gate_sits_before_any_work_in_the_dispatch():
    assert re.search(r"^  down\) confirm_destroy down;", TEXT, re.M) and re.search(r"^  reset\) confirm_destroy reset;", TEXT, re.M)
