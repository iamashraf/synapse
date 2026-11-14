import subprocess
import time
from pathlib import Path

SLOT = str(Path(__file__).resolve().parent.parent / "scripts" / "test_slot.sh")


def test_one_slot_runs_two_commands_in_sequence(tmp_path):
    env = {"PATH": "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin", "TEST_SLOTS": "1", "TEST_SLOT_DIR": str(tmp_path)}
    t0 = time.monotonic()
    runs = [subprocess.Popen([SLOT, "sleep", "1"], env=env, stderr=subprocess.PIPE, text=True) for _ in range(2)]
    errs = [p.communicate()[1] for p in runs]
    assert [p.returncode for p in runs] == [0, 0]
    assert time.monotonic() - t0 >= 2  # the second waited for the first
    assert any("waiting 1s" in e or "waiting 2s" in e for e in errs)
