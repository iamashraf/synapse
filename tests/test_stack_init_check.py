"""stack.sh init_check: `up` warns when setup is incomplete; SYNAPSE_REQUIRE_INIT=1 refuses."""
import os
import re
import subprocess
from pathlib import Path

STACK = Path(__file__).resolve().parents[1] / "scripts" / "stack.sh"


def fn_of(name):
    text = STACK.read_text()
    start = text.index(f"{name}() {{")
    return text[start:text.index("\n}\n", start) + 3]


def run_check(tmp_path, py_rc, require=False):
    (tmp_path / ".venv/bin").mkdir(parents=True, exist_ok=True)
    py = tmp_path / ".venv/bin/python"
    py.write_text(f'#!/bin/sh\necho "doctor: FAIL env.file: stub" \nexit {py_rc}\n' if py_rc is not None else "")
    if py_rc is None:
        py.unlink()
    env = {"PATH": os.environ["PATH"], **({"SYNAPSE_REQUIRE_INIT": "1"} if require else {})}
    if py_rc is not None:
        py.chmod(0o755)
    script = f'ROOT="{tmp_path}"\n{fn_of("init_check")}\ninit_check\necho CONTINUED\n'
    return subprocess.run(["/bin/sh", "-c", script], capture_output=True, text=True, env=env)


def test_init_check_silent_when_doctor_passes(tmp_path):
    r = run_check(tmp_path, 0)
    assert r.returncode == 0 and "warning" not in r.stderr and "CONTINUED" in r.stdout


def test_init_check_warns_and_continues_by_default(tmp_path):
    r = run_check(tmp_path, 1)
    assert r.returncode == 0 and "CONTINUED" in r.stdout
    assert "warning: secrets missing (above); up creates most of them, scripts/synapse init creates all" in r.stderr


def test_init_check_fails_with_the_flag(tmp_path):
    r = run_check(tmp_path, 1, require=True)
    assert r.returncode == 1 and "CONTINUED" not in r.stdout
    assert "run scripts/synapse init; nothing started" in r.stderr


def test_init_check_skips_with_one_note_when_python_is_missing(tmp_path):
    r = run_check(tmp_path, None)
    assert r.returncode == 0 and "CONTINUED" in r.stdout
    assert len(r.stderr.strip().splitlines()) == 1 and "skipped" in r.stderr


def test_init_check_fails_under_the_flag_when_python_is_missing(tmp_path):
    r = run_check(tmp_path, None, require=True)
    assert r.returncode == 1 and "CONTINUED" not in r.stdout
    assert "run scripts/synapse init; nothing started" in r.stderr


def test_init_check_runs_after_mtls_prepare_and_before_ensure_env_in_up():
    up = fn_of("up")
    assert up.index("mtls_prepare") < up.index("init_check") < up.index("ensure_env")


def test_up_text_is_otherwise_unchanged():
    up = fn_of("up")
    calls = ["ensure_env", "ensure_audit_key", "ensure_staff_token", "ensure_studio_secrets", "ensure_knowledge_read_token",
             "ensure_knowledge_write_token", "ensure_flows_lock", "ensure_demo_pepper"]
    pos = [up.index(c) for c in calls]
    assert pos == sorted(pos)
