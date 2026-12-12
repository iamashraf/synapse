"""console-3 M3: a lookup is a read; last_seen is written only when older than TOUCH, and dead rows go on a timer."""
import sqlite3

from test_console_sessions import env  # noqa: F401  (a fixture)
from synapse.console.sessions import IDLE, PURGE_EVERY, TOUCH


def seen(path):
    return sqlite3.connect(path).execute("SELECT last_seen FROM sessions").fetchall()


def test_a_burst_of_lookups_writes_last_seen_once_a_minute(env):
    s, clock, path = env
    sid, _ = s.create(1)
    t0 = clock.t
    clock.t += TOUCH - 1
    assert s.lookup(sid) and seen(path) == [(t0,)]  # fresh enough: no write
    clock.t += 2
    assert s.lookup(sid) and seen(path) == [(clock.t,)]  # older than TOUCH: refreshed


def test_an_expired_session_is_refused_at_once_and_its_row_goes_on_the_timer(env):
    s, clock, path = env
    sid, _ = s.create(1)
    s.lookup("x")  # runs the first purge
    clock.t += IDLE + 1
    s._purged = clock.t  # the timer has just run
    assert s.lookup(sid) is None and len(seen(path)) == 1  # refused by the query; the purge timer has not run out yet
    clock.t += PURGE_EVERY
    s.lookup("x")
    assert seen(path) == []
