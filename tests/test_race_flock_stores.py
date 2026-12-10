"""Races on the flock-guarded files: the flows lock, the demo seed file and the sealed voiceprint store.
Threads and processes are released together; the file must keep every acknowledged change and never show a torn state."""
import os
import threading

import numpy as np
import pytest

from race_procs import run_procs
from race_util import race, race_ok
from synapse import seedfile
from synapse.callstate.voiceprints import VoicePrints
from synapse.flow.lock import LockTimeout, flow_lock

N, ROUNDS = 8, 5


# ---- flows lock ----------------------------------------------------------------------------------------------

def test_exclusive_flow_lock_loses_no_update_and_readers_never_see_a_torn_pair(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    a.write_text("0"), b.write_text("0")
    torn = []
    with flow_lock(tmp_path):  # creates .lock: a shared reader that finds no lock file reads unlocked by design (read-only mounts)
        pass

    def work(i):
        for _ in range(10):
            if i % 2:  # a reader of both files under the shared lock
                with flow_lock(tmp_path, shared=True):
                    x, y = a.read_text(), b.read_text()
                    if x != y:
                        torn.append((x, y))
            else:  # a read-modify-write of both, with a yield between the two files
                with flow_lock(tmp_path):
                    n = int(a.read_text()) + 1
                    a.write_text(str(n))
                    os.sched_yield()
                    b.write_text(str(n))
    for _ in range(ROUNDS):
        a.write_text("0"), b.write_text("0")
        race_ok(N, work)
        assert a.read_text() == b.read_text() == str(N // 2 * 10)  # every writer's increments kept
    assert not torn, torn[:3]


def test_flow_lock_is_released_when_the_holder_raises_and_a_waiter_gets_it_or_times_out(tmp_path):
    held, release = threading.Event(), threading.Event()

    def holder():
        with flow_lock(tmp_path):
            held.set()
            release.wait(30)
    t = threading.Thread(target=holder, daemon=True)
    t.start()
    assert held.wait(30)
    with pytest.raises(LockTimeout):  # busy while held
        with flow_lock(tmp_path, timeout=0.2):
            pass
    release.set()
    t.join(30)
    with flow_lock(tmp_path, timeout=5):  # free the moment the holder leaves
        pass
    for _ in range(20):  # an exception inside the block must not keep the lock
        with pytest.raises(ZeroDivisionError):
            with flow_lock(tmp_path):
                1 / 0
    with flow_lock(tmp_path, timeout=5):
        pass


# ---- seed file -----------------------------------------------------------------------------------------------

def secret(i, n):
    return f"fake-secret-{i:02d}{n:04d}"


def test_seedfile_threads_writing_sections_keep_every_section(tmp_path):
    p = tmp_path / "seed.txt"
    seedfile.write_section(p, "base", [("k", "base-user", "fake-secret-base")])
    race_ok(N, lambda i: [seedfile.write_section(p, f"s{i}", [("k", f"u{i}", secret(i, n))]) for n in range(8)])
    assert sorted(seedfile.read_section_names(p)) == sorted(["base", *(f"s{i}" for i in range(N))])
    for i in range(N):
        assert seedfile.read_section(p, f"s{i}") == [("k", f"u{i}", secret(i, 7))]  # each writer's last write survived
    assert seedfile.read_section(p, "base") == [("k", "base-user", "fake-secret-base")]
    assert os.stat(p).st_mode & 0o777 == 0o600


def test_seedfile_processes_writing_sections_keep_every_section(tmp_path):
    p = tmp_path / "seed.txt"
    seedfile.write_section(p, "base", [("k", "base-user", "fake-secret-base")])
    body = """
from synapse import seedfile
p = args[0]
for n in range(6):
    seedfile.write_section(p, "s" + i, [("k", "u" + i, "fake-secret-%s%04d" % (i, n))])
"""
    for rc, err in run_procs(tmp_path, 6, body, str(p)):
        assert rc == 0, err
    assert sorted(seedfile.read_section_names(p)) == sorted(["base", *(f"s{i}" for i in range(6))])
    for i in range(6):
        assert seedfile.read_section(p, f"s{i}") == [("k", f"u{i}", f"fake-secret-{i}0005")]


# ---- sealed voiceprint store ---------------------------------------------------------------------------------

KEY = bytes(range(32))


def vec(i):
    v = np.zeros(256)
    v[i % 256] = 1.0
    return v


def make_store(tmp_path):
    key_file = tmp_path / "vp.key"
    key_file.write_bytes(KEY)
    key_file.chmod(0o600)
    path = tmp_path / "vp.sealed"
    VoicePrints({}).save(path, KEY)
    return path, key_file


def test_voiceprint_threads_enrolling_and_forgetting_keep_every_acknowledged_change(tmp_path):
    path, key_file = make_store(tmp_path)
    vp = VoicePrints.load(path, key_file)
    per = 5

    def work(i):
        for n in range(per):
            vp.enrol(f"C{i}-{n}", [vec(n)])
        vp.enrol(f"gone{i}", [vec(i)])
        assert vp.delete(f"gone{i}")
        assert not vp.has(f"gone{i}")
    race_ok(N, work)
    fresh = VoicePrints.load(path, key_file)  # what a restart would see
    assert sorted(fresh._t) == sorted(f"C{i}-{n}" for i in range(N) for n in range(per))
    assert sorted(vp._templates()) == sorted(fresh._t)


def test_voiceprint_readers_racing_a_writer_never_fail_or_see_a_half_state(tmp_path):
    path, key_file = make_store(tmp_path)
    vp = VoicePrints.load(path, key_file)
    reader = VoicePrints.load(path, key_file)
    done = threading.Event()
    seen = []

    def work(i):
        if i == 0:
            for n in range(12):
                vp.enrol(f"C{n}", [vec(n)])
            done.set()
            return
        while not done.is_set():
            ids = set(reader._templates())
            seen.append(ids)
            assert ids == {f"C{n}" for n in range(len(ids))}  # a prefix of the enrolments, in order, never a hole
    race_ok(4, work)
    assert set(reader._templates()) == {f"C{n}" for n in range(12)}


def test_voiceprint_processes_enrolling_keep_every_acknowledged_change(tmp_path):
    path, key_file = make_store(tmp_path)
    body = """
import numpy as np
from synapse.callstate.voiceprints import VoicePrints
vp = VoicePrints.load(args[0], args[1])
for n in range(6):
    v = np.zeros(256); v[n] = 1.0
    vp.enrol("C%s-%d" % (i, n), [v])
"""
    for rc, err in run_procs(tmp_path, 4, body, str(path), str(key_file)):
        assert rc == 0, err
    fresh = VoicePrints.load(path, key_file)
    assert sorted(fresh._t) == sorted(f"C{i}-{n}" for i in range(4) for n in range(6))
