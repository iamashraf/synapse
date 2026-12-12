import sqlite3
from datetime import UTC, datetime, timedelta

import pytest

from synapse.studio import store as store_mod
from synapse.studio.assistant.store import AssistantStore
from synapse.studio.store import Store, StoreError

T0 = datetime(2026, 11, 13, tzinfo=UTC)


class Clock:
    def __init__(self):
        self.t = T0

    def __call__(self):
        return self.t


@pytest.fixture
def env(tmp_path):
    clock = Clock()
    st = Store(tmp_path / "studio.db", clock=clock)
    yield AssistantStore(st, clock=clock), st, clock
    st.close()


def test_create_session_limit_three_open(env):
    a, _, _ = env
    for _ in range(3):
        a.create_session("adm-0101", "admin")
    with pytest.raises(StoreError) as e:
        a.create_session("adm-0101", "admin")
    assert e.value.code == "limit"
    a.create_session("adm-0103", "admin")


def test_messages_append_ordered_and_paged(env):
    a, _, _ = env
    s = a.create_session("adm-0101", "admin")
    ids = [a.add_message(s.id, "admin", {"text": str(i)}) for i in range(5)]
    assert ids == sorted(ids)
    p = a.messages(s.id, limit=2)
    assert [m["payload"]["text"] for m in p.items] == ["0", "1"] and p.next
    p2 = a.messages(s.id, after=int(p.next), limit=10)
    assert [m["payload"]["text"] for m in p2.items] == ["2", "3", "4"] and p2.next is None


def test_messages_newest_is_the_tail_in_order(env):
    a, _, _ = env
    s = a.create_session("adm-0101", "admin")
    for i in range(5):
        a.add_message(s.id, "admin", {"text": str(i)})
    p = a.messages(s.id, limit=2, newest=True)
    assert [m["payload"]["text"] for m in p.items] == ["3", "4"] and p.next is None


def test_get_session_other_user_none(env):
    a, _, _ = env
    s = a.create_session("adm-0101", "admin")
    assert a.get_session(s.id, user="adm-0101") == s
    assert a.get_session(s.id, user="adm-0103") is None
    assert a.get_session("nope", user="adm-0101") is None


def test_usage_accumulates(env):
    a, _, clock = env
    s = a.create_session("adm-0101", "admin")
    clock.t += timedelta(minutes=1)
    a.add_usage(s.id, 100)
    s = a.add_usage(s.id, 50, turns=2)
    assert (s.turns, s.tokens) == (3, 150) and s.last_at > s.created_at


def test_purge_deletes_sessions_messages_proposals_older_than_30_days_and_keeps_newer(env):
    a, st, clock = env
    old = a.create_session("adm-0101", "admin")
    a.add_message(old.id, "admin", {"text": "x"})
    st._db.execute("INSERT INTO assistant_proposals (id, session, kind, name, body, diff, risk, status, issues, created_at) "
                   "VALUES ('p1', ?, 'agent', 'a', '{}', '{}', 'R0', 'staged', '[]', 'x')",
                   (old.id,))
    clock.t += timedelta(days=31)
    new = a.create_session("adm-0101", "admin")
    a.add_message(new.id, "admin", {"text": "y"})
    assert a.purge(now=clock.t) == 1
    assert a.get_session(old.id, user="adm-0101") is None and a.get_session(new.id, user="adm-0101")
    for table, n in (("assistant_messages", 1), ("assistant_proposals", 0)):
        assert st._db.execute(f"SELECT count(*) FROM {table}").fetchone()[0] == n


def test_retention_job_runs_at_startup_and_daily(tmp_path):
    clock = Clock()
    st = Store(tmp_path / "s.db", clock=clock)
    a = AssistantStore(st, clock=clock)
    s = a.create_session("adm-0101", "admin")
    clock.t += timedelta(days=31)
    assert AssistantStore(st, clock=clock).get_session(s.id, user="adm-0101") is None
    s2 = a.create_session("adm-0101", "admin")
    clock.t += timedelta(hours=1)
    assert a.purge_if_due(now=clock.t) == 0
    clock.t += timedelta(days=30)
    assert a.purge_if_due(now=clock.t) == 1 and a.get_session(s2.id, user="adm-0101") is None
    st.close()


def test_migration_opens_a_database_made_by_the_previous_migration(tmp_path):
    path = tmp_path / "old.db"
    db = sqlite3.connect(path, autocommit=True)
    for m in store_mod.MIGRATIONS[:-1]:
        m(db)
    db.execute("INSERT INTO meta VALUES ('schema_version', ?)", (str(len(store_mod.MIGRATIONS) - 1),))
    db.execute("INSERT INTO drafts (kind, name, rev, body, updated_by, updated_at, editors) "
               "VALUES ('agent', 'a', 1, '{}', 'u', 'x', '[]')")
    db.close()
    st = Store(path)
    assert st.get_draft("agent", "a").rev == 1
    assert st._db.execute("SELECT proposed_by FROM drafts").fetchone() == (None,)
    AssistantStore(st).create_session("adm-0101", "admin")
    st.close()


def test_idle_session_expires_and_does_not_count_as_open(env):
    a, _, clock = env
    old = [a.create_session("adm-0101", "admin") for _ in range(3)]
    clock.t += timedelta(hours=9)
    assert a.get_session(old[0].id, user="adm-0101").status == "expired"
    a.create_session("adm-0101", "admin")
    live = a.create_session("adm-0103", "admin")
    clock.t += timedelta(hours=7)
    a.add_message(live.id, "admin", {"text": "still here"})
    clock.t += timedelta(hours=7)
    assert a.get_session(live.id, user="adm-0103").status == "open"


def test_pending_turn_clears_after_ten_minutes(env):
    a, _, clock = env
    sid = a.create_session("adm-0101", "admin").id
    assert not a.has_pending_turn(sid)
    a.add_message(sid, "admin", {"text": "hi"})
    assert a.has_pending_turn(sid)
    clock.t += timedelta(minutes=9)
    assert a.has_pending_turn(sid)
    clock.t += timedelta(minutes=2)
    assert not a.has_pending_turn(sid)


def test_add_admin_message_unless_pending_is_one_step(env):
    a, _, _ = env
    sid = a.create_session("adm-0101", "admin").id
    assert a.add_admin_message_unless_pending(sid, {"text": "one"}) is not None
    assert a.add_admin_message_unless_pending(sid, {"text": "two"}) is None
    a.add_message(sid, "assistant", {"say": "done"})
    assert a.add_admin_message_unless_pending(sid, {"text": "three"}) is not None


def test_idle_and_pending_limits_are_settings(tmp_path):
    clock = Clock()
    st = Store(tmp_path / "s.db", clock=clock)
    a = AssistantStore(st, clock=clock, idle=timedelta(minutes=5), pending_max=timedelta(minutes=1))
    sid = a.create_session("adm-0101", "admin").id
    a.add_message(sid, "admin", {"text": "hi"})
    clock.t += timedelta(seconds=90)
    assert not a.has_pending_turn(sid)
    assert a.get_session(sid, user="adm-0101").status == "open"
    clock.t += timedelta(minutes=5)
    assert a.get_session(sid, user="adm-0101").status == "expired"
    st.close()


def test_beat_runs_the_retention_purge_in_a_long_running_service(env):
    a, st, clock = env
    s = a.create_session("adm-0101", "admin")
    clock.t += timedelta(days=31)
    a.beat()
    assert a.get_session(s.id, user="adm-0101") is None


def test_set_status_never_overwrites_a_session_that_already_ended(env):
    a, _, _ = env
    s = a.create_session("adm-0101", "admin")
    a.close(s.id)
    assert a.set_status(s.id, "ended_misuse").status == "closed"


def test_add_usage_adds_to_the_day_total_in_one_statement(env):
    a, _, _ = env
    s = a.create_session("adm-0101", "admin")
    a.add_usage(s.id, 10)
    a.add_usage(s.id, 5)
    assert a.daily_tokens("adm-0101") == 15
