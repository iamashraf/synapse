"""Run a script in N processes that start together: each is ready, waits for a `go` file, then runs (a condition, not a sleep)."""
import subprocess
import sys
import time
from pathlib import Path

PRELUDE = """
import sys, time
from pathlib import Path
sync, i = sys.argv[1], sys.argv[2]
args = sys.argv[3:]
Path(sync, f"ready{i}").touch()
while not Path(sync, "go").exists():
    time.sleep(0.005)
"""


def run_procs(tmp_path: Path, n: int, body: str, *args: str, timeout: float = 120.0) -> list[tuple[int, str]]:
    """Each process runs PRELUDE then `body`; `sync`, `i` (its number) and `args` are in scope. Returns (exit code, stderr)."""
    sync = tmp_path / "sync"
    sync.mkdir(exist_ok=True)
    for old in sync.iterdir():
        old.unlink()
    ps = [subprocess.Popen([sys.executable, "-c", PRELUDE + body, str(sync), str(i), *args], stderr=subprocess.PIPE, text=True)
          for i in range(n)]
    deadline = time.monotonic() + timeout
    while len(list(sync.glob("ready*"))) < n and time.monotonic() < deadline and all(p.poll() is None for p in ps):
        time.sleep(0.01)
    (sync / "go").touch()
    out = []
    for p in ps:
        try:
            _, err = p.communicate(timeout=max(deadline - time.monotonic(), 1))
        except subprocess.TimeoutExpired:
            p.kill()
            _, err = p.communicate()
            err += "\nTIMEOUT"
        out.append((p.returncode, err))
    return out
