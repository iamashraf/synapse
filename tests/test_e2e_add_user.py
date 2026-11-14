"""e2e/lib/add-user.py answers a password prompt twice under a pty and never hangs on a command that does not prompt."""
import os
import stat
import subprocess
import sys
import time
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "e2e" / "lib" / "add-user.py"
PASSWORD = "fake-password-for-the-test"  # obviously fake, never a real credential


def fake_podman(tmp_path: Path, body: str) -> dict:
    # like the real `podman exec`: typed input reaches the command only with -i, and a password prompt needs a terminal (-t)
    guard = "import sys\nif '-i' not in sys.argv or '-t' not in sys.argv:\n    import time\n    time.sleep(60)\n"
    exe = tmp_path / "podman"
    exe.write_text(f"#!{sys.executable}\n{guard}{body}")
    exe.chmod(exe.stat().st_mode | stat.S_IEXEC)
    return {**os.environ, "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}", "DEMO_PASSWORD": PASSWORD, "ADD_USER_TIMEOUT": "3"}


def run(env: dict) -> tuple[subprocess.CompletedProcess, float]:
    t0 = time.time()
    r = subprocess.run([sys.executable, str(SCRIPT), "synapse-console-1", "demo1-test", "admin"], env=env, capture_output=True, text=True, timeout=30)
    return r, time.time() - t0


def test_both_password_prompts_are_answered_and_the_exit_code_is_reported(tmp_path):
    env = fake_podman(tmp_path, "import getpass, sys\na = getpass.getpass('Password: ')\nb = getpass.getpass('Password again: ')\nsys.exit(0 if a and a == b else 1)\n")
    r, _ = run(env)
    assert r.stdout.strip() == "exit=0"
    assert PASSWORD not in r.stdout + r.stderr


def test_a_command_that_fails_reports_its_exit_code(tmp_path):
    env = fake_podman(tmp_path, "import getpass, sys\ngetpass.getpass('Password: ')\ngetpass.getpass('Password again: ')\nsys.exit(3)\n")
    assert run(env)[0].stdout.strip() == "exit=3"


def test_a_command_that_never_prompts_is_killed_at_the_time_limit(tmp_path):
    env = fake_podman(tmp_path, "import time\ntime.sleep(60)\n")
    r, took = run(env)
    assert r.stdout.strip() == "exit=-9" and took < 15
