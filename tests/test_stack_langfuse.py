"""stack.sh and the langfuse profile (STACK_LANGFUSE, on by default) and the agent replica count (AGENT_REPLICAS). Fake podman, nothing runs."""
import os
import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.usefixtures("operator_shell")  # runs the operator scripts

REPO = Path(__file__).resolve().parents[1]
TEXT = (REPO / "scripts" / "stack.sh").read_text()
FNS = TEXT[TEXT.index("compose() {"):TEXT.index("demo_banner()")]
REPLICAS = TEXT[TEXT.index('N="${AGENT_REPLICAS:-}"'):TEXT.index('P="${COMPOSE_PROJECT')]


def run(tmp_path, script, env=None, env_file=""):
    tmp_path.mkdir(parents=True, exist_ok=True)
    (tmp_path / ".env").write_text(env_file)
    podman = tmp_path / "podman"
    podman.write_text('#!/bin/sh\necho "host=[${STACK_LANGFUSE_HOST-UNSET}] $*"\n')
    podman.chmod(0o755)
    e = {k: v for k, v in os.environ.items() if k not in ("AGENT_REPLICAS", "STACK_LANGFUSE", "COMPOSE_PROFILES")}
    e |= {"PATH": f"{tmp_path}:{os.environ['PATH']}", **(env or {})}
    return subprocess.run(["sh", "-c", f'ROOT="{REPO}"\nENV_FILE="{tmp_path}/.env"\n{script}'], capture_output=True, text=True, timeout=30, env=e)


def test_langfuse_is_on_by_default_and_off_with_stack_langfuse_0(tmp_path):
    r = run(tmp_path / "a", FNS + "\ncompose up -d")
    assert r.returncode == 0 and r.stdout.startswith("host=[UNSET] ") and "--profile langfuse up -d" in r.stdout
    r = run(tmp_path / "b", FNS + "\ncompose up -d", env={"STACK_LANGFUSE": "0"})
    assert r.returncode == 0 and r.stdout.startswith("host=[] ") and "--profile langfuse" not in r.stdout


@pytest.mark.parametrize("shell, env_file, want", [(None, "", 5), ("2", "", 2), (None, "AGENT_REPLICAS=3\n", 3), ("2", "AGENT_REPLICAS=3\n", 2)])
def test_agent_replicas_come_from_the_shell_then_env_then_the_compose_default(tmp_path, shell, env_file, want):
    r = run(tmp_path, REPLICAS + '\necho "$REPLICAS|$AGENT_REPLICAS"', env={"AGENT_REPLICAS": shell} if shell else None, env_file=env_file)
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == " ".join(f"agent-{i}" for i in range(1, want + 1)) + f"|{want}"


@pytest.mark.parametrize("bad", ["0", "x", "-1", "2.5"])
def test_a_bad_agent_replicas_value_starts_nothing(tmp_path, bad):
    r = run(tmp_path, REPLICAS, env={"AGENT_REPLICAS": bad})
    assert r.returncode == 1 and "AGENT_REPLICAS must be a positive integer" in r.stderr
