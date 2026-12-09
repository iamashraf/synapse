"""N worker processes write the tools audit chain into one TOOLS_AUDIT_DIR at once: none loses a row to the lock,
every chain directory verifies, and a console reader running meanwhile never sees a transient 503."""
import subprocess
import sys
import time
from pathlib import Path

import pytest

from synapse.audit.keys import KeyRing, keygen
from synapse.audit.verify import verify_dir

pytestmark = pytest.mark.slow  # worker subprocesses racing on one audit chain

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


# ---- c0 fixes: new-dir window, wiped segments, dir filter, per-dir coverage

from synapse.audit.chain import Chain  # noqa: E402
from synapse.audit.row import AuditEvent, SubjectRef  # noqa: E402
from synapse.console.errors import ApiError  # noqa: E402
from synapse.console.tools_api import _chain_rows  # noqa: E402
from synapse.audit.verify import chain_dirs  # noqa: E402

RES = "tool:x"
FRESH = """
import sys
from synapse.workers import connector_tools
s = connector_tools.audit_sink({"TOOLS_AUDIT_DIR": sys.argv[1], "TOOLS_AUDIT_KEY_DIR": sys.argv[2]})
for n in range(3):
    s.write("worker", "tools.call", "tool:x", "success", "%032x" % n, "tool_ok")
"""


def ev(i=0):
    return AuditEvent(kind="outcome", action="tools.call", decision="ok", rule_id="P-TOOL", reason="tool_ok",
                      subject=SubjectRef(), call_id="%032x" % i, resource=RES)


def mk(root, name, n=4, close=True):
    c = Chain("w", root / name, KeyRing(root.parent / "keys"))
    c.open()
    for i in range(n):
        c.write(ev(i))
    if close:
        c.close()
    return root / name


@pytest.fixture
def tree(tmp_path):
    keygen(tmp_path / "keys")
    root = tmp_path / "root"
    root.mkdir()
    return root, tmp_path / "keys"


def code_of(root, keys):
    with pytest.raises(ApiError) as e:
        _chain_rows(root, keys, RES)
    assert e.value.status_code == 503 if hasattr(e.value, "status_code") else True
    return e.value.details["code"]


def test_reader_started_first_never_sees_a_new_worker_dir_as_broken(tmp_path):  # mutant: head-missing tolerance off
    keygen(tmp_path / "keys")
    bad, reads = [], 0
    for it in range(8):
        root = tmp_path / f"r{it}"
        root.mkdir()
        ps = [subprocess.Popen([sys.executable, "-c", FRESH, str(root), str(tmp_path / "keys")]) for _ in range(2)]
        while any(p.poll() is None for p in ps):  # the reader is already looping when each worker creates its dir
            reads += 1
            try:
                _chain_rows(root, tmp_path / "keys", RES)
            except ApiError as e:
                bad.append((it, e.details))
        assert all(p.wait() == 0 for p in ps)
    assert reads > 8 and not bad, bad[:3]


def test_row_written_but_head_not_yet_is_a_new_dir_not_an_error(tree):  # the window itself, deterministic
    root, keys = tree
    d = mk(root, "w-1-aaaaaaaa", 0)  # audit.start only (seq 0)
    (d / "chain.head").unlink()
    assert _chain_rows(root, keys, RES) == []


def test_head_missing_after_more_rows_is_still_truncated(tree):  # mutant: tolerate a missing head at any seq
    root, keys = tree
    d = mk(root, "w-1-aaaaaaaa", 4)
    (d / "chain.head").unlink()
    assert code_of(root, keys) == "truncated"


def test_wiped_segments_with_head_left_is_truncated(tree):  # mutant: chain_dirs lists only dirs with segments
    root, keys = tree
    mk(root, "w-0-aaaaaaaa")
    d = mk(root, "w-1-aaaaaaaa")
    for f in d.glob("audit-*.jsonl"):
        f.unlink()
    assert code_of(root, keys) == "truncated"


def test_only_real_worker_dirs_are_listed(tree, tmp_path):  # mutants: symlinks followed, any name accepted
    root, keys = tree
    good = mk(root, "w-12-0a1b2c3d")
    other = mk(tmp_path / "elsewhere", "w-1-aaaaaaaa")
    (root / "link").symlink_to(other)
    (root / "w-13-0a1b2c3e").symlink_to(other)  # right name, but a symlink
    mk(root, "junk-name")
    mk(root, ".hidden")
    mk(root, "w-12-nothex")
    assert chain_dirs(root) == [good]


def test_a_tampered_non_first_dir_is_reported(tree):  # mutant: verify only the first dir
    root, keys = tree
    for k in range(3):
        mk(root, f"w-{k}-aaaaaaaa")
    seg = next((root / "w-2-aaaaaaaa").glob("audit-*.jsonl"))
    seg.write_bytes(seg.read_bytes().replace(b'"tool_ok"', b'"tool_no"', 1))
    assert code_of(root, keys) in ("malformed", "mac")


def test_a_malformed_mid_file_line_fails_even_with_tail_tolerance(tree):  # mutant: tolerate every malformed line
    root, keys = tree
    d = mk(root, "w-1-aaaaaaaa", 4)
    seg = next(d.glob("audit-*.jsonl"))
    lines = seg.read_bytes().split(b"\n")
    lines[2] = b"{not json"
    seg.write_bytes(b"\n".join(lines))
    assert code_of(root, keys) == "malformed"


def test_a_restart_in_the_same_pid_gets_a_new_dir(tree):  # mutant: dir name = pid only
    from synapse.workers import connector_tools as ct
    root, keys = tree
    env = {"TOOLS_AUDIT_DIR": str(root), "TOOLS_AUDIT_KEY_DIR": str(keys)}
    ct._CHAINS.clear()
    ct.audit_sink(env).write("worker", "tools.call", RES, "success", "%032x" % 1, "tool_ok")
    ct._CHAINS.clear()  # a restart that reuses the pid
    ct.audit_sink(env).write("worker", "tools.call", RES, "success", "%032x" % 2, "tool_ok")
    ct._CHAINS.clear()
    assert len(chain_dirs(root)) == 2 and len(_chain_rows(root, keys, RES)) == 2


def test_head_created_while_the_reader_walked_is_a_new_dir_not_an_error(tree, monkeypatch):  # the race, deterministic
    from synapse.audit import verify
    root, keys = tree
    d = mk(root, "w-1-aaaaaaaa", 4)  # rows 0-4 and a head: the worker kept writing after the reader's first head read
    real = verify.read_head
    calls = iter([None])
    monkeypatch.setattr(verify, "read_head", lambda p: next(calls, ...) if False else (None if next(calls, 1) is None else real(p)))
    assert verify_dir(d, KeyRing(keys), tolerate_tail=True).ok
