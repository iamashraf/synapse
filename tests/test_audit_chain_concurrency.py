"""N worker processes write the tools audit chain into one TOOLS_AUDIT_DIR at once: none loses a row to the lock,
every chain directory verifies, and a console reader running meanwhile never sees a transient 503."""
import subprocess
import sys
import time
from pathlib import Path

import pytest

from synapse.audit.keys import KeyRing, keygen
from synapse.audit.verify import verify_dir

N, ROWS = 4, 25
WRITER = """
import os, sys, time
from pathlib import Path
from synapse.workers import connector_tools
root, keys, sync, i, rows = sys.argv[1:6]
sink = connector_tools.audit_sink({"TOOLS_AUDIT_DIR": root, "TOOLS_AUDIT_KEY_DIR": keys})  # all N hold their sink before any writes
Path(sync, f"ready{i}").touch()
while not Path(sync, "go").exists():
    time.sleep(0.01)
for n in range(int(rows)):
    sink.write("worker", "tools.call", "tool:lookup_crm", "success", "%032x" % (int(i) * 1000 + n), "tool_ok")
"""


def run_writers(tmp_path, reader=None):
    keys, root, sync = tmp_path / "keys", tmp_path / "chain", tmp_path / "sync"
    keygen(keys)
    sync.mkdir()
    ps = [subprocess.Popen([sys.executable, "-c", WRITER, str(root), str(keys), str(sync), str(i), str(ROWS)],
                           stderr=subprocess.PIPE, text=True) for i in range(N)]
    deadline = time.time() + 60
    while len(list(sync.glob("ready*"))) < N and time.time() < deadline and all(p.poll() is None for p in ps):
        time.sleep(0.02)
    (sync / "go").touch()
    seen = []
    while any(p.poll() is None for p in ps):
        if reader:
            seen.append(reader(root, keys))
    return root, keys, [(p.wait(), p.stderr.read()) for p in ps], seen


def test_concurrent_worker_processes_lose_no_audit_row(tmp_path):  # mutants: one shared directory (lock), a forked chain
    root, keys, outs, _ = run_writers(tmp_path)
    assert all(rc == 0 for rc, _ in outs), outs  # base: AuditLocked in N-1 writers
    dirs = sorted({p.parent for p in root.rglob("audit-*.jsonl")})
    assert len(dirs) == N
    reports = [verify_dir(d, KeyRing(keys)) for d in dirs]
    assert all(r.ok for r in reports), reports
    assert sum(r.rows for r in reports) == N * (ROWS + 1)  # each chain: audit.start + its rows


def test_reader_never_reports_a_transient_503_while_writers_run(tmp_path):
    from synapse.console.tools_api import _chain_rows
    from synapse.console.errors import ApiError

    def reader(root, keys):
        try:
            return len(_chain_rows(root, keys, "tool:lookup_crm"))
        except ApiError as e:  # a half-written last line, a head a row behind
            return e.code
    root, keys, outs, seen = run_writers(tmp_path, reader)
    assert all(rc == 0 for rc, _ in outs), outs
    assert all(isinstance(x, int) for x in seen), [x for x in seen if not isinstance(x, int)][:3]
    assert len(_chain_rows(root, keys, "tool:lookup_crm")) == N * ROWS
