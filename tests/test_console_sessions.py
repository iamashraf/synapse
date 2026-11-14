"""Server-side sessions: hashed ids, expiry, rotation, destroy."""
import hashlib
import sqlite3

import pytest

from synapse.console.sessions import ABSOLUTE, IDLE, Sessions
from synapse.console.store import init


class Clock:
    def __init__(self):
        self.t = 1_000_000.0

    def __call__(self):
        return self.t


@pytest.fixture
def env(tmp_path):
    clock = Clock()
    path = init(tmp_path)
    return Sessions(path, clock), clock, path


def test_only_the_hash_is_stored(env):
    s, _, path = env
    sid, csrf = s.create(1)
    stored = sqlite3.connect(path).execute("SELECT id_hash FROM sessions").fetchall()
    assert stored == [(hashlib.sha256(sid.encode()).hexdigest(),)]
    assert len(sid) >= 43 and sid != csrf
    assert s.lookup(sid).csrf == csrf and s.lookup(sid).user_id == 1


def test_unknown_and_garbage_ids(env):
    s, _, _ = env
    assert s.lookup("nope") is None and s.lookup("") is None


def test_idle_expiry_slides_with_use(env):
    s, clock, _ = env
    sid, _ = s.create(1)
    clock.t += IDLE - 1
    assert s.lookup(sid)
    clock.t += IDLE - 1
    assert s.lookup(sid)  # touched, still alive
    clock.t += IDLE + 1
    assert s.lookup(sid) is None


def test_absolute_expiry_even_when_active(env):
    s, clock, _ = env
    sid, _ = s.create(1)
    while clock.t < 1_000_000.0 + ABSOLUTE - IDLE:
        clock.t += IDLE - 1
        assert s.lookup(sid)
    clock.t = 1_000_000.0 + ABSOLUTE + 1
    assert s.lookup(sid) is None


def test_rotation_destroys_the_old_id(env):
    s, _, _ = env
    old, _ = s.create(1)
    new, _ = s.create(1, replace=old)
    assert s.lookup(old) is None and s.lookup(new)


def test_destroy_and_lazy_purge(env):
    s, clock, path = env
    a, _ = s.create(1)
    b, _ = s.create(2)
    s.destroy(a)
    assert s.lookup(a) is None
    clock.t += ABSOLUTE + 1
    s.create(3)  # purges the expired row for b
    assert sqlite3.connect(path).execute("SELECT count(*) FROM sessions").fetchone() == (1,)
    s.destroy("never existed")  # no error


def test_destroy_for_user(env):
    s, _, _ = env
    a, _ = s.create(1)
    b, _ = s.create(2)
    s.destroy_user(1)
    assert s.lookup(a) is None and s.lookup(b)


def test_timing_constants():
    assert (IDLE, ABSOLUTE) == (15 * 60, 8 * 3600)


def test_at_most_five_live_sessions_per_user_oldest_ends(env):
    s, clock, _ = env
    other, _ = s.create(2)
    ids = []
    for _ in range(6):
        clock.t += 1
        ids.append(s.create(1)[0])
    assert s.lookup(ids[0]) is None  # the oldest ended
    assert all(s.lookup(i) for i in ids[1:]) and s.lookup(other)
