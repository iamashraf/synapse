import os

import numpy as np
import pytest

from synapse.callstate.voiceprints import VoicePrints, read_key_file
from synapse.voiceprint import EMBEDDING_DIM

KEY = bytes(range(32))


def unit(i):
    v = np.zeros(EMBEDDING_DIM)
    v[i] = 1.0
    return v


@pytest.fixture
def files(tmp_path):
    key = tmp_path / "key"
    key.write_bytes(KEY)
    key.chmod(0o600)
    return tmp_path / "seed.bin", key


def test_round_trip_and_score(files):
    seed, key = files
    VoicePrints({"C1001": unit(0)}).save(seed, KEY)
    assert oct(seed.stat().st_mode & 0o777) == "0o600"
    vp = VoicePrints.load(seed, key)
    assert vp.has("C1001") and not vp.has("C1002")
    assert vp.score("C1001", unit(0)) == pytest.approx(1.0) and vp.score("C1001", unit(1)) == pytest.approx(0.0)
    assert vp.score("C1002", unit(0)) is None


def test_template_digits_not_in_file_bytes(files):
    seed, _ = files
    t = np.random.default_rng(1).normal(size=EMBEDDING_DIM)
    VoicePrints({"C1001": t}).save(seed, KEY)
    raw = seed.read_bytes()
    assert b"C1001" not in raw and str(float(t[0] / np.linalg.norm(t)))[:8].encode() not in raw


def test_tampered_byte_refused(files):
    seed, key = files
    VoicePrints({"C1001": unit(0)}).save(seed, KEY)
    b = bytearray(seed.read_bytes())
    b[-20] ^= 1
    seed.write_bytes(bytes(b))
    with pytest.raises(ValueError):
        VoicePrints.load(seed, key)


def test_wrong_key_refused(files, tmp_path):
    seed, _ = files
    VoicePrints({"C1001": unit(0)}).save(seed, KEY)
    other = tmp_path / "other"
    other.write_bytes(b"\x01" * 32)
    other.chmod(0o600)
    with pytest.raises(ValueError):
        VoicePrints.load(seed, other)


def test_plaintext_json_seed_refused(files):
    seed, key = files
    seed.write_text('{"C1001": [%s]}' % ",".join(["0.1"] * EMBEDDING_DIM))
    seed.chmod(0o600)
    with pytest.raises(ValueError):
        VoicePrints.load(seed, key)


def test_no_key_file_refused(files):
    seed, _ = files
    VoicePrints({"C1001": unit(0)}).save(seed, KEY)
    with pytest.raises(ValueError):
        VoicePrints.load(seed, None)


def test_nonce_differs_between_rewrites(files):
    seed, _ = files
    vp = VoicePrints({"C1001": unit(0)})
    vp.save(seed, KEY)
    a = seed.read_bytes()
    vp.save(seed, KEY)
    b = seed.read_bytes()
    assert a[4:16] != b[4:16] and a != b


def test_key_file_mode_644_refused(files):
    seed, key = files
    VoicePrints({"C1001": unit(0)}).save(seed, KEY)
    key.chmod(0o644)
    with pytest.raises(ValueError, match="owner only"):
        VoicePrints.load(seed, key)


def test_seed_mode_644_refused(files):
    seed, key = files
    VoicePrints({"C1001": unit(0)}).save(seed, KEY)
    seed.chmod(0o644)
    with pytest.raises(ValueError, match="owner only"):
        VoicePrints.load(seed, key)


def test_hex_key_accepted_and_bad_key_refused(tmp_path):
    k = tmp_path / "k"
    k.write_text(KEY.hex() + "\n")
    k.chmod(0o600)
    assert read_key_file(k) == KEY
    k.write_text("abcd")
    with pytest.raises(ValueError):
        read_key_file(k)


def test_bad_template_refused():
    for bad in (np.zeros(EMBEDDING_DIM), np.ones(255), np.full(EMBEDDING_DIM, np.inf)):
        with pytest.raises(ValueError):
            VoicePrints({"C1001": bad})


def test_no_export_and_repr_shows_a_count():
    vp = VoicePrints({"C1001": unit(0)})
    assert {n for n in dir(vp) if not n.startswith("_")} <= {"has", "score", "delete", "load", "save", "path", "enrol"}  # enrol takes vectors in and returns nothing: no way out
    assert repr(vp) == "VoicePrints(1 customers)" and "C1001" not in repr(vp)


def test_delete_rewrites_the_file_atomically_mode_600(files):
    seed, key = files
    VoicePrints({"C1001": unit(0), "C1002": unit(1)}).save(seed, KEY)
    vp = VoicePrints.load(seed, key)
    assert vp.delete("C1001") and not vp.delete("C1001")
    again = VoicePrints.load(seed, key)
    assert not again.has("C1001") and again.has("C1002")
    assert oct(seed.stat().st_mode & 0o777) == "0o600" and [p.name for p in seed.parent.iterdir() if p.name.startswith(".vp-")] == []


@pytest.mark.parametrize("step", ["fsync", "replace"])
def test_a_crash_mid_rewrite_leaves_the_old_store_whole(files, monkeypatch, step):
    """The erasure's rewrite: a failed fsync or rename keeps the old sealed file, the template in memory and no temp file."""
    seed, key = files
    VoicePrints({"C1001": unit(0), "C1002": unit(1)}).save(seed, KEY)
    before = seed.read_bytes()
    vp = VoicePrints.load(seed, key)

    def boom(*a, **kw):
        raise OSError("disk")
    monkeypatch.setattr(os, step, boom)
    with pytest.raises(OSError):
        vp.delete("C1001")
    monkeypatch.undo()
    assert seed.read_bytes() == before and vp.has("C1001") and VoicePrints.load(seed, key).has("C1001")
    assert [p.name for p in seed.parent.iterdir() if p.name.startswith(".vp-")] == []


# Several writers share one sealed file: call-state's threads, and `demo_voice_enrol.sh reenrol` in its own container. Each change
# re-reads the file under a lock, so a stale in-memory copy can neither hide a template from an erasure nor drop one it never saw.
def two_on_one_file(files):
    seed, key = files
    VoicePrints({"C1002": unit(1)}).save(seed, KEY)
    return VoicePrints.load(seed, key), VoicePrints.load(seed, key), seed, key


def test_erasure_finds_a_template_another_writer_added(files):
    callstate, reenrol, seed, key = two_on_one_file(files)
    reenrol.enrol("C1001", [unit(0)])  # call-state's memory has not seen it
    assert callstate.delete("C1001") is True  # the erasure reports what the file held
    assert not VoicePrints.load(seed, key).has("C1001")


def test_a_forget_of_another_customer_keeps_a_template_another_writer_added(files):
    callstate, reenrol, seed, key = two_on_one_file(files)
    reenrol.enrol("C1001", [unit(0)])
    assert callstate.delete("C1002") is True
    again = VoicePrints.load(seed, key)
    assert again.has("C1001") and not again.has("C1002")


def test_reads_see_a_re_enrolment_by_another_writer_without_a_restart(files):
    callstate, reenrol, _, _ = two_on_one_file(files)
    assert callstate.score("C1001", unit(0)) is None
    reenrol.enrol("C1001", [unit(0)])
    assert callstate.has("C1001") and callstate.score("C1001", unit(0)) == pytest.approx(1.0)


def test_a_replaced_file_that_no_longer_opens_fails_closed(files):
    callstate, _, seed, _ = two_on_one_file(files)
    assert callstate.has("C1002")
    seed.write_bytes(b"\x00broken")
    os.utime(seed, ns=(1, 1))
    assert not callstate.has("C1002") and callstate.score("C1002", unit(1)) is None


def test_two_concurrent_forgets_of_one_customer_both_succeed(files):
    import threading
    seed, key = files
    VoicePrints({"C1001": unit(0), "C1002": unit(1)}).save(seed, KEY)
    vp = VoicePrints.load(seed, key)
    start, out, errors = threading.Barrier(8), [], []

    def forget():
        start.wait()
        try:
            out.append(vp.delete("C1001"))
        except Exception as e:  # a KeyError here was a false "partial: voiceprint"
            errors.append(e)
    ts = [threading.Thread(target=forget) for _ in range(8)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert errors == [] and out.count(True) == 1 and out.count(False) == 7
    assert not VoicePrints.load(seed, key).has("C1001") and VoicePrints.load(seed, key).has("C1002")


def test_an_enrol_racing_a_forget_never_brings_the_erased_template_back(files):
    import threading
    seed, key = files
    for _ in range(20):
        VoicePrints({"C1001": unit(0)}).save(seed, KEY)
        a, b = VoicePrints.load(seed, key), VoicePrints.load(seed, key)
        start = threading.Barrier(2)
        t1 = threading.Thread(target=lambda: (start.wait(), a.delete("C1001")))
        t2 = threading.Thread(target=lambda: (start.wait(), b.enrol("C1002", [unit(2)])))
        t1.start(); t2.start(); t1.join(); t2.join()
        final = VoicePrints.load(seed, key)
        assert not final.has("C1001") and final.has("C1002")


def test_a_stale_temp_file_is_swept_and_a_fresh_one_kept(files):
    import time
    seed, key = files
    VoicePrints({"C1001": unit(0)}).save(seed, KEY)
    old, new = seed.parent / ".vp-crashed", seed.parent / ".vp-inflight"
    for p in (old, new):
        p.write_bytes(b"sealed copy")
    t = time.time() - 3600
    os.utime(old, (t, t))
    VoicePrints.load(seed, key).delete("C1001")
    assert not old.exists() and new.exists()
    lock = seed.parent / ".vp.lock"
    assert lock.exists() and lock.stat().st_mode & 0o777 == 0o600


def test_a_store_moved_aside_is_not_recreated_with_stale_templates(files):
    seed, key = files
    VoicePrints({"C1001": unit(0), "C1002": unit(1)}).save(seed, KEY)
    vp = VoicePrints.load(seed, key)
    seed.rename(seed.parent / "aside.bin")  # what `enrol` tells an operator to do to start over
    vp.delete("C1002")
    assert not seed.exists() and not vp.has("C1001")  # gone is empty: A's stale copy is never written back


def test_a_store_built_before_its_file_exists_reads_and_erases_the_file_later(files):
    seed, key = files
    vp = VoicePrints(path=seed, key_file=key)  # call-state on empty folders: the key file may not exist yet either
    assert not vp.has("C1001")
    VoicePrints(path=seed, key=KEY).enrol("C1001", [unit(0)])
    assert vp.has("C1001") and vp.delete("C1001") and not VoicePrints.load(seed, key).has("C1001")


def test_a_held_store_lock_times_out_and_changes_nothing(files, monkeypatch, clock_bound):
    import fcntl
    import time
    seed, key = files
    VoicePrints({"C1001": unit(0)}).save(seed, KEY)
    vp = VoicePrints.load(seed, key)
    before = seed.read_bytes()
    monkeypatch.setattr(VoicePrints, "_LOCK_WAIT", 0.3)
    fd = os.open(seed.parent / ".vp.lock", os.O_RDWR | os.O_CREAT, 0o600)
    fcntl.flock(fd, fcntl.LOCK_EX)
    try:
        t0 = time.monotonic()
        with pytest.raises(TimeoutError):
            vp.delete("C1001")
        with pytest.raises(TimeoutError):
            vp.enrol("C1002", [unit(1)])
        assert not clock_bound or time.monotonic() - t0 < 3
    finally:
        os.close(fd)
    assert seed.read_bytes() == before and vp.has("C1001")


def test_save_syncs_the_folder_after_the_rename(tmp_path, monkeypatch):
    """The rename is durable only once the folder's entry is on disk: a crash after it must not bring back the old store."""
    import stat
    seed, events, real_fsync, real_replace = tmp_path / "vp.seal", [], os.fsync, os.replace
    monkeypatch.setattr(os, "fsync", lambda fd: (events.append(("fsync", stat.S_ISDIR(os.fstat(fd).st_mode), os.fstat(fd).st_ino)), real_fsync(fd))[1])
    monkeypatch.setattr(os, "replace", lambda a, b: (events.append(("replace",)), real_replace(a, b))[1])
    VoicePrints({"C1001": unit(0)}).save(seed, KEY)
    assert events.index(("replace",)) < events.index(("fsync", True, tmp_path.stat().st_ino))


def test_seal_uses_a_new_nonce_each_time_and_binds_the_header():
    from synapse.callstate.seal import MAGIC, NONCE, open_sealed, seal
    a, b = seal(b"same", KEY), seal(b"same", KEY)
    assert a[:len(MAGIC)] == MAGIC and a[len(MAGIC):len(MAGIC) + NONCE] != b[len(MAGIC):len(MAGIC) + NONCE]
    assert open_sealed(a, KEY) == open_sealed(b, KEY) == b"same"
    with pytest.raises(ValueError):
        open_sealed(a[:len(MAGIC) + 1] + bytes([a[len(MAGIC) + 1] ^ 1]) + a[len(MAGIC) + 2:], KEY)  # one nonce byte changed
