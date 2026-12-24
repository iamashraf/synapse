"""scripts/vm_resize_window.sh with a fake podman first in PATH: the dry run prints every step and calls only read-only podman
subcommands; --execute is refused without both safety flags. Nothing real runs."""
import os
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "vm_resize_window.sh"
READ_ONLY = {"machine list", "ps"}
STEPS = ["scripts/stack.sh down", "podman machine stop podman-machine-default", "podman machine set --cpus 8 --memory 20480 podman-machine-default",
         "podman machine start podman-machine-default", "scripts/stack.sh up", "scripts/stack.sh status"]


def run(tmp_path, *args, **env):
    fake = tmp_path / "podman"
    calls = tmp_path / "calls"
    fake.write_text(f'#!/bin/sh\necho "$*" >> "{calls}"\n'
                    'case "$1 $2" in "machine list") echo "podman-machine-default*|true|true|10|36GiB|300GiB" ;; esac\n'
                    'case "$1" in ps) echo synapse-agent-1; echo oncall-watcher-1 ;; esac\n')
    fake.chmod(0o755)
    e = {**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}", **env}
    r = subprocess.run(["bash", str(SCRIPT), *args], capture_output=True, text=True, timeout=30, env=e)
    return r, calls.read_text().splitlines() if calls.exists() else []


@pytest.mark.parametrize("args", [(), ("--dry-run",)])
def test_dry_run_is_the_default_prints_every_step_and_calls_only_read_only_podman(tmp_path, args):
    r, calls = run(tmp_path, *args)
    assert r.returncode == 0, r.stderr
    for s in STEPS:
        assert "WOULD RUN: " in r.stdout and s in r.stdout, s
    assert "oncall containers running: oncall-watcher-1" in r.stdout and "tell the oncall agent first" in r.stdout
    assert calls and all(c.split(" ", 2)[0] == "ps" or " ".join(c.split()[:2]) in READ_ONLY for c in calls), calls


@pytest.mark.parametrize("flags", [("--execute",), ("--execute", "--oncall-told"), ("--execute", "--i-checked-no-call")])
def test_execute_is_refused_without_both_safety_flags(tmp_path, flags):
    r, calls = run(tmp_path, *flags)
    assert r.returncode != 0 and "refused" in r.stderr
    assert calls == []  # refused before any pre-check, so no podman call at all


def test_the_target_size_comes_from_the_environment(tmp_path):
    r, _ = run(tmp_path, VM_CPUS="6", VM_MEMORY_MIB="14336")
    assert r.returncode == 0 and "podman machine set --cpus 6 --memory 14336 podman-machine-default" in r.stdout


def test_a_bad_size_is_refused(tmp_path):
    r, calls = run(tmp_path, VM_CPUS="eight")
    assert r.returncode == 2 and calls == []
