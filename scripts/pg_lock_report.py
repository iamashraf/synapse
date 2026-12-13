#!/usr/bin/env python3
"""Read a Postgres server log and fail on deadlocks and long lock waits. Usage (docs/4-testing.md "Running on Postgres"):

    scripts/pg_lock_report.py synapse-pgtest-$USER             # reads `podman logs` of that container
    scripts/pg_lock_report.py --log-file server.log --max-wait-ms 3000

The server needs `log_lock_waits=on` and `deadlock_timeout=1s`. Exit 1 on any `deadlock detected` or any lock wait longer
than --max-wait-ms (default 2000). Statements over the server's log_min_duration_statement are listed, not failed."""
from __future__ import annotations

import argparse
import re
import subprocess
import sys

DEADLOCK = re.compile(r"ERROR:\s+deadlock detected")
WAIT = re.compile(r"process (\d+) (?:still waiting for|acquired) (.+?) after ([\d.]+) ms")
SLOW = re.compile(r"duration: [\d.]+ ms\s+(?:statement|execute|parse|bind)\b")


def parse(text: str, max_wait_ms: float) -> tuple[list[str], list[str], list[str]]:
    """Return (deadlocks, long lock waits, slow statements), each as log lines."""
    deadlocks, waits, slow = [], [], []
    for line in text.splitlines():
        if DEADLOCK.search(line):
            deadlocks.append(line.strip())
        elif (m := WAIT.search(line)) and float(m.group(3)) > max_wait_ms:
            waits.append(line.strip())
        elif SLOW.search(line):
            slow.append(line.strip())
    return deadlocks, waits, slow


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("container", nargs="?", help="Podman container name whose logs to read")
    ap.add_argument("--log-file", help="read this file instead of `podman logs`")
    ap.add_argument("--max-wait-ms", type=float, default=2000)
    args = ap.parse_args()
    if bool(args.container) == bool(args.log_file):
        ap.error("give a container name or --log-file, not both or neither")
    if args.log_file:
        text = open(args.log_file, encoding="utf-8", errors="replace").read()
    else:
        r = subprocess.run(["podman", "logs", args.container], capture_output=True, text=True, check=False)
        if r.returncode:
            sys.exit(f"podman logs failed: {r.stderr.strip()}")
        text = r.stdout + r.stderr
    deadlocks, waits, slow = parse(text, args.max_wait_ms)
    for title, rows in (("deadlocks", deadlocks), (f"lock waits over {args.max_wait_ms:g} ms", waits), ("slow statements", slow)):
        print(f"{title}: {len(rows)}")
        for row in rows[:20]:
            print("  " + row[:300])
    return 1 if deadlocks or waits else 0


if __name__ == "__main__":
    sys.exit(main())
