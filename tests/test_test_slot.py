import re
import subprocess
import time
from pathlib import Path

SLOT = str(Path(__file__).resolve().parent.parent / "scripts" / "test_slot.sh")


def _env(tmp_path, slots="1"):
    return {"PATH": "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin", "TEST_SLOTS": slots, "TEST_SLOT_DIR": str(tmp_path)}


def test_one_slot_runs_two_commands_in_sequence(tmp_path):
    t0 = time.monotonic()
    runs = [subprocess.Popen([SLOT, "sleep", "1"], env=_env(tmp_path), stderr=subprocess.PIPE, text=True) for _ in range(2)]
    errs = [p.communicate()[1] for p in runs]
    assert [p.returncode for p in runs] == [0, 0]
    assert time.monotonic() - t0 >= 2  # the second waited for the first
    assert all(re.search(r"after waiting \d+s", e) for e in errs)


def test_the_command_keeps_the_callers_stdin(tmp_path):
    out = subprocess.run([SLOT, "cat"], env=_env(tmp_path), input="hello", capture_output=True, text=True)
    assert out.stdout == "hello"


def test_missing_command_exits_127_and_bad_slot_count_is_refused(tmp_path):
    assert subprocess.run([SLOT, "no-such-cmd-xyz"], env=_env(tmp_path), capture_output=True).returncode == 127
    for bad in ("0", "abc", ""):
        assert subprocess.run([SLOT, "true"], env=_env(tmp_path, bad), capture_output=True).returncode != 0
