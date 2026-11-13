"""stack.sh ensure_env: adds only the missing Langfuse keys, keeps old lines and mode 600, never prints a value, stops on an empty one."""
import os
import stat
import subprocess
from pathlib import Path

STACK = Path(__file__).resolve().parents[1] / "scripts" / "stack.sh"


def run(tmp_path):
    # the functions only, taken from stack.sh between LF_KEYS and langfuse_port_ok (sourcing the whole script would run a command)
    text = STACK.read_text()
    keys = next(line for line in text.splitlines() if line.startswith("LF_KEYS="))
    body = text[text.index("make_env() {"):text.index("# Langfuse's page answers")]
    script = f'ENV_FILE="{tmp_path}/.env"\n{keys}\n{body}\nensure_env\n'
    return subprocess.run(["sh", "-c", script], capture_output=True, text=True, timeout=30)


def test_a_piece_1_env_gains_every_langfuse_key_and_keeps_its_lines(tmp_path):
    env = tmp_path / ".env"
    env.write_text("LIVEKIT_API_KEY=APIabc\nLIVEKIT_API_SECRET=" + "s" * 64 + "\n")
    env.chmod(0o644)
    r = run(tmp_path)
    assert r.returncode == 0, r.stderr
    lines = env.read_text().splitlines()
    assert lines[:2] == ["LIVEKIT_API_KEY=APIabc", "LIVEKIT_API_SECRET=" + "s" * 64]
    got = dict(line.split("=", 1) for line in lines)
    assert len([k for k in got if k.startswith("LANGFUSE_")]) == 11
    assert got["LANGFUSE_PUBLIC_KEY"].startswith("pk-lf-") and len(got["LANGFUSE_PUBLIC_KEY"]) == 6 + 32
    assert got["LANGFUSE_SECRET_KEY"].startswith("sk-lf-") and len(got["LANGFUSE_ENCRYPTION_KEY"]) == 64
    assert stat.S_IMODE(env.stat().st_mode) == 0o600
    assert not [v for v in got.values() if v and v in r.stdout + r.stderr]  # names only, never a value
    before = env.read_text()
    assert run(tmp_path).returncode == 0 and env.read_text() == before  # a second run adds nothing


def test_an_empty_value_stops_and_names_the_variable_only(tmp_path):
    assert run(tmp_path).returncode == 0  # creates .env with every key
    env = tmp_path / ".env"
    env.write_text(env.read_text().replace(next(line for line in env.read_text().splitlines() if line.startswith("LANGFUSE_REDIS_AUTH=")), "LANGFUSE_REDIS_AUTH="))
    r = run(tmp_path)
    assert r.returncode != 0 and "LANGFUSE_REDIS_AUTH is missing or empty" in r.stderr
