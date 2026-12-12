"""A local model is slower than Claude: the LLM attempt timeout and the first-token deadlines come from the environment."""
import os
import subprocess
import sys

CODE = "from synapse.workers import agent, base; print(agent.LLM_CONN.timeout, base.FIRST_TOKEN_DEADLINE, base.HANDOFF_FIRST_TOKEN_DEADLINE)"


def run(**env):
    out = subprocess.run([sys.executable, "-c", CODE], env={**os.environ, **env}, capture_output=True, text=True, timeout=120)
    return out.stdout.split() if out.returncode == 0 else out.stderr


def test_defaults_are_unchanged():
    assert run() == ["8.0", "4.5", "6.0"]


def test_env_raises_the_timeout_and_deadlines():
    assert run(LLM_ATTEMPT_TIMEOUT="20", FIRST_TOKEN_DEADLINE="18", HANDOFF_FIRST_TOKEN_DEADLINE="19") == ["20.0", "18.0", "19.0"]


def test_a_deadline_at_or_above_the_attempt_timeout_stops_startup():
    assert "must be below LLM_ATTEMPT_TIMEOUT" in run(LLM_ATTEMPT_TIMEOUT="6")
    assert "must be below LLM_ATTEMPT_TIMEOUT" in run(FIRST_TOKEN_DEADLINE="9")
