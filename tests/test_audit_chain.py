import json
import os
import shutil
import stat
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from synapse.audit.chain import AuditUnavailable, Chain, _system
from synapse.audit.keys import KeyRing, keygen
from synapse.audit.row import AuditEvent, SubjectRef
from synapse.audit.verify import verify_dir

ROOT = Path(__file__).resolve().parent.parent
SUBJECT = SubjectRef(identity="browser", listener="public", audience="caller")
GOOD = dict(kind="decision", action="call.verify", decision="deny", rule_id="P2", reason="account locked",
            subject=SUBJECT, call_id="a" * 32, customer="C1001")


def event(i: int = 0, kind: str = "decision") -> AuditEvent:
    return AuditEvent(**{**GOOD, "kind": kind, "suppressed": i})


def make_chain(tmp_path: Path, name: str = "a", *, key_from: Path | None = None, **kw) -> Chain:
    keydir = tmp_path / name / "keys"
    if key_from:
        keydir.mkdir(parents=True, mode=0o700)
        shutil.copy(key_from / "k0001.key", keydir / "k0001.key")
    keygen(keydir, if_absent=True)
    return Chain("callstate", tmp_path / name / "log", KeyRing(keydir), **kw)


def write_n(chain: Chain, n: int) -> None:
    for i in range(n):
        chain.write(event(i, ("decision", "attempt", "outcome")[i % 3]))


def segs(d: Path) -> list[Path]:
    return sorted(d.glob("audit-*.jsonl"))


def lines_of(path: Path) -> list[str]:
    return path.read_text().splitlines()


def rows(chain: Chain) -> list[dict]:
    return [json.loads(x) for s in segs(chain.log_dir) for x in lines_of(s)]


def edit_line(log_dir: Path, line: int, field: str, to) -> None:
    p = segs(log_dir)[-1]
    ls = lines_of(p)
    d = json.loads(ls[line - 1])
    d[field] = to
    ls[line - 1] = json.dumps(d, sort_keys=True, separators=(",", ":"))
    p.write_text("\n".join(ls) + "\n")


def verify(chain_or_dir, keys=None):
    d = getattr(chain_or_dir, "log_dir", chain_or_dir)
    return verify_dir(d, keys or chain_or_dir.keys)


def run_cli(*args) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(ROOT / "scripts" / "audit_verify.py"), *args],
                          capture_output=True, text=True, timeout=60)


@pytest.fixture
def chain(tmp_path) -> Chain:
    c = make_chain(tmp_path)
    c.open()
    return c


def test_rows_chain_and_verify(chain):
    write_n(chain, 5)
    r = verify(chain)
    assert r.ok and r.rows == 6 and r.error is None and r.segments == 1  # 5 events plus audit.start
    assert [x["seq"] for x in rows(chain)] == list(range(6)) and rows(chain)[0]["action"] == "audit.start"


def test_an_empty_directory_verifies(tmp_path):
    keygen(tmp_path / "k")
    assert verify_dir(tmp_path / "empty", KeyRing(tmp_path / "k")).ok


# ---- tamper tests: each is detected, with the file, the line and the code ---------------------------------

def test_edit_one_row_names_that_row(chain):
    write_n(chain, 5)
    edit_line(chain.log_dir, line=3, field="reason", to="bad credentials")
    r = verify(chain)
    assert not r.ok and (r.error.code, r.error.line, r.error.seq, r.error.file) == ("mac", 3, 2, "audit-000001.jsonl")


def test_delete_a_middle_row_is_a_seq_gap(chain):
    write_n(chain, 5)
    p = segs(chain.log_dir)[0]
    ls = lines_of(p)
    del ls[2]
    p.write_text("\n".join(ls) + "\n")
    r = verify(chain)
    assert (r.error.code, r.error.line) == ("seq", 3)


def test_reorder_two_rows_breaks_prev(chain):
    write_n(chain, 5)
    p = segs(chain.log_dir)[0]
    ls = lines_of(p)
    ls[2], ls[3] = ls[3], ls[2]
    p.write_text("\n".join(ls) + "\n")
    r = verify(chain)
    assert (r.error.code, r.error.line) == ("prev", 3)


def test_replaying_a_row_is_detected(chain):
    write_n(chain, 4)
    p = segs(chain.log_dir)[0]
    ls = lines_of(p)
    p.write_text("\n".join(ls + [ls[2]]) + "\n")
    r = verify(chain)
    assert (r.error.code, r.error.line) == ("prev", 6)


def test_append_a_forged_row_without_the_key_fails_mac(chain):
    write_n(chain, 3)
    last = rows(chain)[-1]
    forged = {**last, "seq": last["seq"] + 1, "prev": last["mac"], "reason": "ok", "mac": "0" * 64}
    with segs(chain.log_dir)[0].open("a") as f:
        f.write(json.dumps(forged) + "\n")
    r = verify(chain)
    assert (r.error.code, r.error.line) == ("mac", 5)


def test_forge_with_a_different_key_fails_mac(chain, tmp_path):
    write_n(chain, 3)
    evil = make_chain(tmp_path, "evil")  # same shape, its own key
    evil.open()
    evil.write(event(9))
    forged = lines_of(segs(evil.log_dir)[0])[-1]
    d = json.loads(forged)
    d.update(seq=rows(chain)[-1]["seq"] + 1, prev=rows(chain)[-1]["mac"])  # fitted to this chain, MAC from the other key
    with segs(chain.log_dir)[0].open("a") as f:
        f.write(json.dumps(d) + "\n")
    assert verify(chain).error.code == "mac"


def test_truncating_the_tail_is_caught_against_head(chain):
    write_n(chain, 5)
    p = segs(chain.log_dir)[0]
    p.write_text("\n".join(lines_of(p)[:-2]) + "\n")
    r = verify(chain)
    assert not r.ok and r.error.code == "truncated" and r.error.file == "chain.head"


def test_deleting_the_head_file_is_caught(chain):
    write_n(chain, 2)
    (chain.log_dir / "chain.head").unlink()
    assert verify(chain).error.code == "truncated"


def test_splicing_two_valid_chains_is_detected(tmp_path):
    b = make_chain(tmp_path, "b")
    a = make_chain(tmp_path, "a", key_from=b.keys.dir)  # both chains valid under the same key
    a.open(), b.open()
    write_n(a, 4), write_n(b, 4)
    la, lb = lines_of(segs(a.log_dir)[0]), lines_of(segs(b.log_dir)[0])
    segs(a.log_dir)[0].write_text("\n".join(la[:3] + lb[3:]) + "\n")  # chain A's first rows, then chain B's tail
    r = verify(a, KeyRing(a.keys.dir))
    assert (r.error.code, r.error.line) == ("prev", 4)


def test_splicing_valid_segments_of_two_chains_is_detected(tmp_path):
    b = make_chain(tmp_path, "b", segment_bytes=600)
    a = make_chain(tmp_path, "a", key_from=b.keys.dir, segment_bytes=600)
    a.open(), b.open()
    write_n(a, 12), write_n(b, 12)
    sa, sb = segs(a.log_dir), segs(b.log_dir)
    assert len(sa) > 3
    shutil.copy(sb[2], sa[2])  # a whole, internally valid segment from the other chain
    r = verify(a, KeyRing(a.keys.dir))
    assert (r.error.code, r.error.file, r.error.line) == ("segment_link", sa[2].name, 1)


def test_a_malformed_line_is_detected(chain):
    write_n(chain, 3)
    with segs(chain.log_dir)[0].open("a") as f:
        f.write("not json\n")
    r = verify(chain)
    assert (r.error.code, r.error.line) == ("malformed", 5)


def test_a_row_with_a_free_text_field_added_is_malformed(chain):
    write_n(chain, 3)
    edit_line(chain.log_dir, 3, "note", "pin 4821")
    assert verify(chain).error.code == "malformed"


# ---- segments, keys, restart ---------------------------------------------------------------------------

def test_segments_roll_and_stay_linked(tmp_path):
    chain = make_chain(tmp_path, segment_bytes=600)
    chain.open()
    write_n(chain, 40)
    ss = segs(chain.log_dir)
    assert len(ss) > 2
    r = verify(chain)
    assert r.ok and r.segments == len(ss)
    first = json.loads(lines_of(ss[1])[0])
    last_prev = json.loads(lines_of(ss[0])[-1])
    assert first["action"] == "audit.segment_open" and first["prev"] == last_prev["mac"] and last_prev["action"] == "audit.segment_close"


def test_removing_a_whole_segment_is_caught(tmp_path):
    chain = make_chain(tmp_path, segment_bytes=600)
    chain.open()
    write_n(chain, 20)
    segs(chain.log_dir)[1].unlink()
    assert verify(chain).error.code == "segment_link"


def test_removing_the_first_segment_is_caught(tmp_path):
    chain = make_chain(tmp_path, segment_bytes=600)
    chain.open()
    write_n(chain, 20)
    segs(chain.log_dir)[0].unlink()
    assert verify(chain).error.code == "segment_link"


def test_removing_the_newest_segment_is_caught_against_head(tmp_path):
    chain = make_chain(tmp_path, segment_bytes=600)
    chain.open()
    write_n(chain, 20)
    segs(chain.log_dir)[-1].unlink()
    assert verify(chain).error.code == "truncated"


def test_key_rotation_keeps_the_chain_verifiable(chain):
    write_n(chain, 3)
    keygen(chain.keys.dir)
    new = chain.rotate_key()
    write_n(chain, 3)
    r = verify(chain, KeyRing(chain.keys.dir))
    assert r.ok and {row["kid"] for row in rows(chain)} == {"k0001", "k0002"} and new == "k0002"
    change = next(x for x in rows(chain) if x["action"] == "audit.key_change")
    assert change["kid"] == "k0001" and change["resource"] == "key:k0002"  # MACed with the old key, names the new
    assert rows(chain)[-1]["kid"] == "k0002"


def test_rotation_survives_a_restart_and_a_segment_roll(tmp_path):
    c = make_chain(tmp_path, segment_bytes=600)
    c.open()
    write_n(c, 3)
    keygen(c.keys.dir)
    c.rotate_key()
    c.close()
    c2 = Chain("callstate", c.log_dir, KeyRing(c.keys.dir), segment_bytes=600)
    write_n(c2, 10)
    assert verify(c2).ok and rows(c2)[-1]["kid"] == "k0002"


def test_rotate_without_a_newer_key_is_refused(chain):
    with pytest.raises(ValueError, match="audit key"):
        chain.rotate_key()


def test_a_kid_switch_without_a_key_change_row_fails(chain):
    write_n(chain, 2)
    keygen(chain.keys.dir)
    chain.keys.reload()
    chain.kid = "k0002"  # the writer changes key without recording it
    chain.write(event(0))
    assert verify(chain, KeyRing(chain.keys.dir)).error.code == "key"


def test_a_row_naming_an_unknown_key_fails(chain):
    write_n(chain, 2)
    assert verify(chain, KeyRing(_other_keys(chain))).error.code == "mac"
    edit_line(chain.log_dir, 2, "kid", "k0009")
    assert verify(chain).error.code == "key"


def _other_keys(chain) -> Path:
    d = chain.keys.dir.parent / "other"
    keygen(d)
    return d


def test_restart_resumes_the_chain(tmp_path):
    c1 = make_chain(tmp_path)
    write_n(c1, 3)  # write opens the chain
    c1.close()
    c2 = make_chain(tmp_path)
    rep = c2.open()
    write_n(c2, 2)
    assert rep.resumed and rep.broken is None and verify(c2).ok and len(rows(c2)) == 6


def test_restart_after_a_clean_segment_close_opens_a_linked_segment(tmp_path):
    c1 = make_chain(tmp_path, segment_bytes=600)
    write_n(c1, 6)
    c1._put(_system("audit.segment_close"))  # crash right after close
    c1.close()
    c2 = make_chain(tmp_path, segment_bytes=600)
    assert c2.open().resumed
    write_n(c2, 2)
    assert verify(c2).ok


def test_broken_tail_at_start_is_quarantined_and_service_continues(tmp_path):
    c1 = make_chain(tmp_path)
    write_n(c1, 4)
    c1.close()
    edit_line(c1.log_dir, line=3, field="reason", to="bad credentials")
    c2 = make_chain(tmp_path)
    rep = c2.open()
    assert rep.broken == "mac" and not rep.resumed
    assert [p.name for p in c1.log_dir.glob("*.broken")] == ["audit-000001.jsonl.broken"]
    c2.write(event(0))  # still serving
    r = verify(c2)
    assert r.ok and r.broken_files == ["audit-000001.jsonl.broken"]
    first = json.loads(lines_of(segs(c2.log_dir)[-1])[0])
    assert first["action"] == "audit.chain_break" and first["reason"] == "chain broken" and first["prev"] == "0" * 64
    out = run_cli("verify", "--log-dir", str(c2.log_dir), "--key-dir", str(c2.keys.dir))
    assert out.returncode == 2 and out.stdout.startswith("ok ")


def test_a_truncated_tail_at_start_is_quarantined_too(tmp_path):
    c1 = make_chain(tmp_path)
    write_n(c1, 5)
    c1.close()
    p = segs(c1.log_dir)[0]
    p.write_text("\n".join(lines_of(p)[:-2]) + "\n")
    c2 = make_chain(tmp_path)
    assert c2.open().broken == "truncated"
    c2.write(event(0))
    assert verify(c2).ok


def test_the_verifier_stays_non_zero_for_a_broken_live_chain(chain):
    write_n(chain, 4)
    edit_line(chain.log_dir, 3, "reason", "bad credentials")
    out = run_cli("verify", "--log-dir", str(chain.log_dir), "--key-dir", str(chain.keys.dir))
    assert out.returncode == 1 and out.stdout.strip() == "broken mac audit-000001.jsonl:3 seq=2"


# ---- crashes, failures, concurrency -----------------------------------------------------------------

def test_a_crash_between_write_and_fsync_leaves_a_verifiable_chain(tmp_path, monkeypatch):
    c = make_chain(tmp_path)
    write_n(c, 3)

    def crash(fd):
        raise OSError("crash")
    monkeypatch.setattr(os, "fsync", crash)
    with pytest.raises(AuditUnavailable):
        c.write(event(0, "attempt"))  # the row reached the file, the fsync did not
    monkeypatch.undo()
    c.close()
    assert verify(c).ok  # the file alone is a valid chain; the head is behind or equal, never ahead
    c2 = make_chain(tmp_path)
    assert c2.open().resumed
    write_n(c2, 3)
    assert verify(c2).ok


def test_a_torn_last_line_is_dropped_and_the_chain_resumes(tmp_path):
    c = make_chain(tmp_path)
    write_n(c, 3)
    c.close()
    with segs(c.log_dir)[0].open("ab") as f:
        f.write(b'{"action":"call.ver')  # the process died mid-write
    c2 = make_chain(tmp_path)
    rep = c2.open()
    write_n(c2, 2)
    assert rep.resumed and rep.broken is None and verify(c2).ok


def test_a_failed_write_raises_audit_unavailable_and_marks_degraded(chain, monkeypatch):
    def boom(fd, data):
        raise OSError("disk full")
    monkeypatch.setattr(os, "write", boom)
    with pytest.raises(AuditUnavailable):
        chain.write(event(0))
    assert chain.degraded
    monkeypatch.undo()
    chain.write(event(1))  # the next write decides whether service continues
    assert not chain.degraded and verify(chain).ok


def test_no_secret_reaches_the_file(chain):
    with pytest.raises(ValueError):
        chain.write(AuditEvent(**{**GOOD, "reason": "pin 4821"}))
    with pytest.raises(ValueError):
        chain.write(AuditEvent.model_construct(**{**GOOD, "reason": "4111 1111 1111 1111"}))
    assert "4821" not in "".join(p.read_text() for p in chain.log_dir.iterdir())
    assert "4111" not in "".join(p.read_text() for p in chain.log_dir.iterdir())


def test_a_full_event_passes_the_scan_with_its_timestamp_and_hashes(chain):
    row = chain.write(AuditEvent(**{**GOOD, "policy": "f" * 64}))
    assert len(row.mac) == 64 and row.ts.endswith("Z")


def test_keys_dir_refuses_loose_or_missing_files(tmp_path):
    def missing(t): return t / "nope"
    def empty(t): (t / "e").mkdir(); return t / "e"
    def short(t): (t / "s").mkdir(); (t / "s" / "k0001.key").write_bytes(b"x" * 5); return t / "s"
    def loose(t):
        d = t / "g"; keygen(d); os.chmod(d / "k0001.key", 0o640); return d
    for bad in (missing, empty, short, loose):
        with pytest.raises(ValueError, match="audit key"):
            KeyRing(bad(tmp_path))


def test_keygen_makes_owner_only_files_and_never_overwrites(tmp_path):
    d = tmp_path / "keys"
    assert keygen(d) == "k0001" and keygen(d) == "k0002" and keygen(d, if_absent=True) == "k0002"
    assert stat.S_IMODE(d.stat().st_mode) == 0o700
    assert all(stat.S_IMODE(p.stat().st_mode) == 0o600 and p.stat().st_size == 32 for p in d.iterdir())
    assert KeyRing(d).kids() == ["k0001", "k0002"] and KeyRing(d).current_kid == "k0002"


def test_cli_never_prints_key_bytes(tmp_path):
    k = tmp_path / "keys"
    out = run_cli("keygen", "--key-dir", str(k))
    assert out.stdout == "k0001\n" and out.stderr == ""
    key = (k / "k0001.key").read_bytes()
    chain = Chain("callstate", tmp_path / "log", KeyRing(k))
    write_n(chain, 3)
    v = run_cli("verify", "--log-dir", str(chain.log_dir), "--key-dir", str(k))
    assert v.returncode == 0 and v.stdout == "ok rows=4 segments=1\n"
    bad = run_cli("verify", "--log-dir", str(chain.log_dir), "--key-dir", str(tmp_path / "missing"))
    assert bad.returncode == 1
    for text in (out.stdout + out.stderr, v.stdout + v.stderr, bad.stdout + bad.stderr):
        assert key.hex() not in text and key.decode("latin-1") not in text


def test_the_logs_never_hold_the_key(chain):
    write_n(chain, 5)
    key = (chain.keys.dir / "k0001.key").read_bytes()
    assert not any(key in p.read_bytes() for p in chain.log_dir.iterdir())


def test_concurrent_writers_keep_one_chain(chain):
    errors = []

    def work(t):
        try:
            for i in range(50):
                chain.write(event(i, ("decision", "attempt", "outcome")[(t + i) % 3]))
        except Exception as e:  # pragma: no cover
            errors.append(e)
    ts = [threading.Thread(target=work, args=(t,)) for t in range(8)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert not errors
    r = verify(chain)
    assert r.ok and r.rows == 401 and [x["seq"] for x in rows(chain)] == list(range(401))


def test_concurrent_writers_across_segment_rolls(tmp_path):
    chain = make_chain(tmp_path, segment_bytes=3000)
    chain.open()
    ts = [threading.Thread(target=lambda: [chain.write(event(i)) for i in range(40)]) for _ in range(8)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    r = verify(chain)
    assert r.ok and r.segments > 5 and [x["seq"] for x in rows(chain)] == list(range(len(rows(chain))))


def test_chain_verifies_after_one_row_per_escalation_state(chain):
    states = ["queued", "offered", "connecting", "live", "returned", "unstaffed", "closed"]
    for st in states:
        chain.write(AuditEvent(**{**GOOD, "kind": "outcome", "decision": "ok", "action": "escalation.move",
                                  "reason": f"escalation {st}", "resource": "esc:0a1b2c3d4e5f"}))
    r = verify(chain)
    assert r.ok and r.rows == len(states) + 1


def test_editing_an_esc_resource_breaks_the_mac(chain):
    chain.write(AuditEvent(**{**GOOD, "kind": "outcome", "decision": "ok", "action": "escalation.move",
                              "reason": "escalation live", "resource": "esc:0a1b2c3d4e5f"}))
    edit_line(chain.log_dir, line=2, field="resource", to="esc:0a1b2c3d4e60")
    r = verify(chain)
    assert not r.ok and r.error.code == "mac"


# ---- rows written before the optional ref and sha fields (fixture made by the unchanged writer) ----------------

OLD = ROOT / "tests" / "fixtures" / "audit_old"


def _old_fixture(tmp_path: Path) -> tuple[Path, Path]:
    keys, log = tmp_path / "keys", tmp_path / "log"
    shutil.copytree(OLD / "keys", keys)
    shutil.copytree(OLD / "log", log)
    os.chmod(keys, 0o700)
    for p in keys.iterdir():
        os.chmod(p, 0o600)
    return keys, log


def test_old_chain_still_verifies(tmp_path):
    keys, log = _old_fixture(tmp_path)
    r = verify_dir(log, KeyRing(keys))
    assert r.ok and r.rows == 4
    c = Chain("callstate", log, KeyRing(keys))  # a new row on top of the old chain keeps it valid
    c.write(event(9))
    assert verify_dir(log, KeyRing(keys)).ok


def test_row_without_ref_and_sha_has_same_canonical_json_as_before(tmp_path):
    from datetime import datetime, timedelta, timezone
    keys, log = _old_fixture(tmp_path / "old")
    t = iter(datetime(2026, 1, 1, tzinfo=timezone.utc) + timedelta(seconds=i) for i in range(1000))
    new_keys = tmp_path / "newkeys"
    shutil.copytree(keys, new_keys)
    c = Chain("callstate", tmp_path / "newlog", KeyRing(new_keys), clock=lambda: next(t))
    for i, k in enumerate(("decision", "attempt", "outcome")):
        c.write(event(i, k))
    c.close()
    assert (tmp_path / "newlog" / "audit-000001.jsonl").read_bytes() == (log / "audit-000001.jsonl").read_bytes()


def test_ref_and_sha_in_the_mac(chain):
    chain.write(AuditEvent(**{**GOOD, "ref": "block:alpha@v001", "sha": "a" * 64}))
    r = [x for x in rows(chain)][-1]
    assert r["ref"] == "block:alpha@v001" and r["sha"] == "a" * 64
    assert verify(chain).ok
    for field, to in (("ref", "block:alpha@v002"), ("sha", "b" * 64)):
        edit_line(chain.log_dir, len(lines_of(segs(chain.log_dir)[-1])), field, to)
        rep = verify(chain)
        assert not rep.ok and rep.error.code == "mac"
        edit_line(chain.log_dir, len(lines_of(segs(chain.log_dir)[-1])), field, r[field])
    assert verify(chain).ok
    dropped = {k: v for k, v in r.items() if k not in ("ref", "sha")}  # removing the fields also breaks the MAC
    p = segs(chain.log_dir)[-1]
    ls = lines_of(p)
    ls[-1] = json.dumps(dropped, sort_keys=True, separators=(",", ":"))
    p.write_text("\n".join(ls) + "\n")
    assert verify(chain).error.code == "mac"


# ---- carry-ins (brief P) -----------------------------------------------------------------------------

def test_a_second_writer_on_one_directory_is_refused_until_the_first_closes(tmp_path):
    from synapse.audit.chain import AuditLocked
    c1 = make_chain(tmp_path)
    c1.open()
    with pytest.raises(AuditLocked) as e:
        make_chain(tmp_path).open()  # same process, its own fd
    assert issubclass(AuditLocked, AuditUnavailable) and str(c1.log_dir) not in str(e.value)
    code = ("import sys; from pathlib import Path; sys.path.insert(0, sys.argv[1]);"
            "from synapse.audit.chain import Chain, AuditLocked; from synapse.audit.keys import KeyRing;"
            "c = Chain('x', Path(sys.argv[2]), KeyRing(Path(sys.argv[3])))\n"
            "try: c.open()\nexcept AuditLocked: sys.exit(7)")
    run = lambda: subprocess.run([sys.executable, "-c", code, str(ROOT), str(c1.log_dir), str(c1.keys.dir)],
                                 capture_output=True, timeout=60).returncode
    assert run() == 7  # another process
    c1.close()
    assert run() == 0
    c3 = make_chain(tmp_path)
    c3.open()  # the subprocess exited, so its lock went with it
    assert verify(c3).ok


@pytest.mark.parametrize("kind", ["decision", "attempt", "outcome"])
def test_a_row_is_fsynced_before_the_head_moves(tmp_path, monkeypatch, kind):
    c = make_chain(tmp_path)
    c.open()
    log = []
    real_sync, real_head = os.fsync, c._write_head
    monkeypatch.setattr(os, "fsync", lambda fd: (log.append("fsync"), real_sync(fd))[1])
    monkeypatch.setattr(c, "_write_head", lambda durable: (log.append("head"), real_head(durable))[1])
    c.write(event(0, kind))
    assert log.index("fsync") < log.index("head")


def test_a_new_segment_syncs_its_directory_before_the_head_moves(tmp_path, monkeypatch):
    c = make_chain(tmp_path)
    log = []
    real_sync, real_head = os.fsync, c._write_head
    monkeypatch.setattr(os, "fsync", lambda fd: (log.append("dir" if os.fstat(fd).st_mode & 0o040000 else "file"),
                                                  real_sync(fd))[1])
    monkeypatch.setattr(c, "_write_head", lambda durable: (log.append("head"), real_head(durable))[1])
    c.open()
    assert log.index("dir") < log.index("head")


def test_a_head_past_the_last_row_is_a_named_failure(chain):
    write_n(chain, 4)
    p = segs(chain.log_dir)[0]
    p.write_text("\n".join(lines_of(p)[:-1]) + "\n")  # the last row never reached the disk, the head did
    r = verify(chain)
    assert not r.ok and r.error.code == "truncated" and r.error.file == "chain.head"


def test_a_broken_chain_at_start_is_set_aside_and_the_verifier_fails_until_cleared(tmp_path):
    c1 = make_chain(tmp_path)
    write_n(c1, 4)
    c1.close()
    edit_line(c1.log_dir, line=3, field="reason", to="bad credentials")
    c2 = make_chain(tmp_path)
    assert c2.open().broken == "mac"
    aside = list(c1.log_dir.glob("*.broken"))
    assert [p.name for p in aside] == ["audit-000001.jsonl.broken"]  # renamed, not deleted
    first = json.loads(lines_of(segs(c2.log_dir)[-1])[0])
    assert first["kind"] == "system" and first["reason"] == "chain broken"
    c2.write(event(0))
    cli = lambda: run_cli("verify", "--log-dir", str(c2.log_dir), "--key-dir", str(c2.keys.dir))
    out = cli()
    assert out.returncode != 0 and "set aside audit-000001.jsonl.broken" in out.stdout
    aside[0].unlink()  # the operator clears it
    assert cli().returncode == 0


def test_a_broken_start_still_refuses_an_action_whose_row_cannot_be_written(tmp_path, monkeypatch):
    c1 = make_chain(tmp_path)
    write_n(c1, 3)
    c1.close()
    edit_line(c1.log_dir, 2, "reason", "bad credentials")
    c2 = make_chain(tmp_path)
    c2.open()
    monkeypatch.setattr(os, "write", lambda fd, data: (_ for _ in ()).throw(OSError("disk full")))
    with pytest.raises(AuditUnavailable):
        c2.write(event(0))
