import ast
import dataclasses
import sqlite3
from pathlib import Path

import pytest

from synapse.callstate import pgconn
from synapse.escalation import store as store_mod
from synapse.escalation.model import Escalation, Presence, Snapshot
from synapse.escalation.store import EscalationStore, EscalationUnavailable

SNAP = Snapshot(20, 180, 30, 120, ("cards",), 60, True)


def conn_at(path):
    return sqlite3.connect(path, isolation_level=None)


def esc(eid="e1", call_id="c1", state="queued", **kw):
    base = dict(eid=eid, call_id=call_id, kind="voice", qid="general", state=state, priority="normal",
                trigger="caller_request", reason="asked_for_person", queued_at=900.0, offered_to=None,
                offer_expires=None, owner=None, accepted_at=None, connect_deadline=None, live_at=None,
                ended_at=None, outcome=None, declined_by=("a",), attachment={"k": 1}, snapshot=SNAP,
                max_wait_at=1080.0, last_directive_at=None, media_lost_since=None)
    base.update(kw)
    return Escalation(**base)


def pres(user="a", **kw):
    base = dict(user=user, state="ready", reason=None, since=1.0, last_heartbeat=2.0, last_idle_at=None,
                skills=("cards",), team="t1", wrapup_until=None, wrapup_extended=False)
    base.update(kw)
    return Presence(**base)


def test_starting_set_is_seeded_once(tmp_path):
    p = tmp_path / "s.db"
    s = EscalationStore(conn_at(p))
    (q,) = s.queues()
    assert (q.qid, q.skills, q.priority, q.ring_s, q.max_wait_s, q.sl_target_s, q.wrapup_s, q.hours, q.tz) == \
        ("general", (), 0, 20, 180, 30, 120, "always", "UTC")
    for name in {"front_door"}:
        assert s.queue_for(name).qid == "general"
    assert s.setting("skill_fallback_s") == 60
    s2 = EscalationStore(conn_at(p))
    assert len(s2.queues()) == 1
    assert s2.conn.execute("SELECT COUNT(*) FROM schema_version").fetchone() == (1,)


def test_rows_roundtrip_and_survive_reopening_the_file(tmp_path):
    p = tmp_path / "s.db"
    s = EscalationStore(conn_at(p))
    e, pr = esc(), pres()
    s.put(e)
    s.put_presence(pr)
    s.set_setting("skill_fallback_s", 90)
    s.put(dataclasses.replace(e, state="offered", offered_to="a"))
    s2 = EscalationStore(conn_at(p))
    assert s2.get("e1") == dataclasses.replace(e, state="offered", offered_to="a")
    assert s2.presence("a") == pr and s2.all_presence() == [pr]
    assert s2.open_escalation_of("c1").eid == "e1"
    assert s2.open_escalation_of("other") is None
    assert s2.setting("skill_fallback_s") == 90
    s2.put(esc("e2", "c2", state="returned"))
    assert [x.eid for x in s2.all_open()] == ["e1"]
    assert s2.open_escalation_of("c2") is None
    assert s2.get("nope") is None and s2.presence("nope") is None
    assert s2.owner_of_call("c1") is None
    s2.put(esc("e3", "c3", state="closed", owner="ann", accepted_at=5.0))
    assert s2.owner_of_call("c3") == "ann"


def test_directives_get_a_per_call_sequence_and_purge_by_age():
    s = EscalationStore(conn_at(":memory:"))
    assert [s.add_directive("c1", "e1", "queued", 10.0), s.add_directive("c1", "e1", "reassure", 20.0),
            s.add_directive("c2", "e2", "nobody", 30.0)] == [1, 2, 1]
    assert [(d.seq, d.key) for d in s.directives_after("c1", 0)] == [(1, "queued"), (2, "reassure")]
    assert [d.seq for d in s.directives_after("c1", 1)] == [2]
    s.purge_directives(15.0)
    assert [d.seq for d in s.directives_after("c1", 0)] == [2]


def test_log_change_and_queue_replacement():
    s = EscalationStore(conn_at(":memory:"))
    s.log_change(5.0, "console", "ring_s", 20, 30, "routing_edit")
    assert s.changes() == [(5.0, "console", "ring_s", 20, 30, "routing_edit")]
    q = dataclasses.replace(s.queues()[0], qid="vip", skills=("cards",))
    s.put_queues([q], {"front_door": "vip"})
    assert [x.qid for x in s.queues()] == ["vip"] and s.queue_for("front_door").skills == ("cards",)
    assert s.queue_for("unmapped").qid == "vip" and s.queue_for("").qid == "vip"  # no mapped agent: the Welcome agent's queue
    s.put_queues([q], {"lost_card": "vip"})
    with pytest.raises(EscalationUnavailable):  # and no Welcome mapping either: nowhere to queue
        s.queue_for("unmapped")


def test_ensure_queue_adds_a_queue_once_and_leaves_the_rest():
    s = EscalationStore(conn_at(":memory:"))
    general, mapping = s.queues(), s.queue_map()
    spec = dataclasses.replace(general[0], qid="specialists", name="Specialists")
    with s.tx():
        assert s.ensure_queue(spec) is True
    with s.tx():
        assert s.ensure_queue(dataclasses.replace(spec, name="Changed")) is False
    assert s.queues() == [*general, spec] and s.queue_map() == mapping


def test_a_failed_write_raises_unavailable_and_changes_nothing():
    s = EscalationStore(conn_at(":memory:"))
    s.conn.execute("DROP TABLE directives")
    with pytest.raises(EscalationUnavailable):
        with s.tx():
            s.put(esc())
            s.add_directive("c1", "e1", "queued", 1.0)
    assert s.get("e1") is None and not s.conn.in_transaction


def test_tx_inside_an_outer_transaction_uses_a_savepoint():
    s = EscalationStore(conn_at(":memory:"))
    s.conn.execute("BEGIN")
    with s.tx():
        s.put(esc())
    assert s.conn.in_transaction and s.get("e1") is not None
    with pytest.raises(RuntimeError):
        with s.tx():
            s.put(esc("e2", "c2"))
            raise RuntimeError
    assert s.get("e2") is None and s.get("e1") is not None
    s.conn.execute("ROLLBACK")
    assert s.get("e1") is None


def test_sql_is_parameterised():
    tree = ast.parse(Path(store_mod.__file__).read_text())
    calls = [n for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
             and n.func.attr in ("execute", "executemany", "executescript")]
    assert calls
    def literal(n):
        return (isinstance(n, ast.Constant) and isinstance(n.value, str)) or (
            isinstance(n, ast.IfExp) and literal(n.body) and literal(n.orelse))
    for c in calls:
        assert literal(c.args[0]), ast.unparse(c)


def test_old_schema_presence_table_gains_the_leaving_mark_and_keeps_rows(tmp_path):
    p = str(tmp_path / "old.db")
    c = conn_at(p)
    c.execute("""CREATE TABLE presence(user TEXT PRIMARY KEY, state TEXT, reason TEXT, since REAL, last_heartbeat REAL, last_idle_at REAL,
        skills TEXT, team TEXT, display_name TEXT, wrapup_until REAL, wrapup_extended INT)""")
    c.execute("""INSERT INTO presence VALUES('ann', 'ready', NULL, 1.0, 1.0, 1.0, '[]', 't1', 'Ann', NULL, 0)""")
    c.close()
    for _ in range(2):
        s = EscalationStore(conn_at(p))
        old = s.presence("ann")
        assert (old.state, old.left_at, old.wrapup_expired) == ("ready", None, None)
    assert old.left_pages == ()
    s.put_presence(dataclasses.replace(old, wrapup_expired="e" * 12))
    assert s.presence("ann").wrapup_expired == "e" * 12
    s.put_presence(dataclasses.replace(old, left_at=5.0, left_pages=("a" * 32, "b" * 32)))
    assert (s.presence("ann").left_at, s.presence("ann").left_pages) == (5.0, ("a" * 32, "b" * 32))
    s.conn.execute("UPDATE presence SET left_page = ? WHERE user = 'ann'", ("c" * 32,))
    assert s.presence("ann").left_pages == ("c" * 32,)


def test_an_old_presence_table_loses_its_name_column_and_keeps_every_other_field(tmp_path):
    p = str(tmp_path / "old.db")
    c = conn_at(p)
    c.execute("""CREATE TABLE presence(user TEXT PRIMARY KEY, state TEXT, reason TEXT, since REAL, last_heartbeat REAL, last_idle_at REAL,
        skills TEXT, team TEXT, display_name TEXT, wrapup_until REAL, wrapup_extended INT)""")
    c.execute("""INSERT INTO presence VALUES('agent-0001', 'not_ready', 'break', 1.0, 2.0, 3.0, '["cards"]', 't1', 'ann.k', 9.0, 1)""")
    c.close()
    for _ in range(2):
        s = EscalationStore(conn_at(p))
        assert "display_name" not in pgconn.columns(s.conn, "presence")  # a stored login name is gone, not just unread
        got = s.presence("agent-0001")
        assert (got.state, got.reason, got.since, got.last_heartbeat, got.last_idle_at, got.skills, got.team, got.wrapup_until,
                got.wrapup_extended) == ("not_ready", "break", 1.0, 2.0, 3.0, ("cards",), "t1", 9.0, True)
    s.put_presence(dataclasses.replace(got, left_at=5.0, wrapup_expired="e" * 12))
    assert (s.presence("agent-0001").left_at, s.presence("agent-0001").wrapup_expired, s.presence("agent-0001").team) == (5.0, "e" * 12, "t1")


def test_old_schema_directives_table_gains_text_and_keeps_rows(tmp_path):
    p = str(tmp_path / "old.db")
    c = conn_at(p)
    c.execute("CREATE TABLE directives(call_id TEXT, seq INT, eid TEXT, key TEXT, ts REAL, PRIMARY KEY(call_id, seq))")
    c.execute("INSERT INTO directives VALUES('c1', 1, 'e1', 'queued', 1.0)")
    c.close()
    for _ in range(2):
        s = EscalationStore(conn_at(p))
        assert [(d.seq, d.key, d.text) for d in s.directives_after("c1", 0)] == [(1, "queued", None)]
        assert s.conn.execute("SELECT taken FROM directives").fetchall() == [(1,)]
        assert [r[1] for r in s.conn.execute("PRAGMA table_info(directives)")].count("taken") == 1
    assert s.add_directive("c1", "e1", "person_say", 2.0, "hello") == 2
    assert s.directives_after("c1", 1)[0].text == "hello"


def test_purge_directive_text_blanks_old_text_keeps_the_row():
    s = EscalationStore(conn_at(":memory:"))
    s.add_directive("c1", "e1", "person_say", 10.0, "old")
    s.add_directive("c1", "e1", "person_say", 100.0, "new")
    s.add_directive("c1", "e1", "queued", 10.0)
    assert s.purge_directive_text(50.0) == 1
    assert [(d.seq, d.text) for d in s.directives_after("c1", 0)] == [(1, None), (2, "new"), (3, None)]


def _person(s, text="hi", call="c1", author="ann"):
    return s.add_directive(call, "e1", "person_say", 1.0, text, author=author)


def _held(s, state="live", owner="ann"):
    """Escalation e1 of c1 in `state`, owned by `owner`: what a person turn's state is checked against."""
    s.conn.execute("INSERT OR REPLACE INTO escalations(eid, call_id, state, owner) VALUES('e1', 'c1', ?, ?)", (state, owner))


def test_take_person_directive_is_once_and_only_for_that_calls_person_say():
    s = EscalationStore(conn_at(":memory:"))
    _held(s)
    q, a = s.add_directive("c1", "e1", "queued", 1.0), _person(s)
    assert s.directive_state("c1", a) == "open" and s.directive_state("c1", q) is None and s.directive_state("c2", a) is None
    assert s.take_person_directive("c1", a) is True and s.take_person_directive("c1", a) is False
    assert s.directive_state("c1", a) == "taken" and s.take_person_directive("c1", q) is False


def test_directive_cursor_is_before_the_oldest_person_turn_not_yet_taken_else_before_the_newest():
    s = EscalationStore(conn_at(":memory:"))
    assert s.directive_cursor("c1") == 0
    q, a, b = s.add_directive("c1", "e1", "queued", 1.0), _person(s, "a"), _person(s, "b")
    assert s.directive_cursor("c1") == a - 1
    s.take_person_directive("c1", a)
    assert s.directive_cursor("c1") == b - 1
    s.take_person_directive("c1", b)
    assert s.directive_cursor("c1") == b - 1
    s.purge_directive_text(10.0)
    c = _person(s, "c")
    s.purge_directive_text(10.0)
    assert s.directive_cursor("c1") == c - 1 and s.take_person_directive("c1", c) is True


def test_purge_directives_never_lets_a_seq_be_reused():
    s = EscalationStore(conn_at(":memory:"))
    _person(s)
    last = _person(s)
    s.purge_directives(1000.0)
    assert s.add_directive("c1", "e1", "queued", 2000.0) == last + 1


def test_a_directive_of_another_call_cannot_be_taken():
    s = EscalationStore(conn_at(":memory:"))
    _held(s)
    a = _person(s, "hi", call="c1")
    assert s.take_person_directive("c2", a) is False and s.directive_state("c1", a) == "open"


@pytest.mark.parametrize("state,owner,author", [("connecting", "ann", "ann"), ("live", "ann", "ann")])
def test_an_open_person_turn_of_the_rows_owner_is_open(state, owner, author):
    s = EscalationStore(conn_at(":memory:"))
    _held(s, state, owner)
    assert s.directive_state("c1", _person(s, author=author)) == "open"


@pytest.mark.parametrize("state,owner,author", [("closed", "ann", "ann"), ("returned", "ann", "ann"), ("live", "sue", "ann"),
                                                ("live", None, "ann"), ("live", "ann", None), (None, None, "ann")])
def test_a_person_turn_whose_author_no_longer_holds_the_row_is_stale(state, owner, author):
    s = EscalationStore(conn_at(":memory:"))
    if state is not None:
        _held(s, state, owner)
    a = _person(s, author=author)
    assert s.directive_state("c1", a) == "stale"
    assert s.take_person_directive("c1", a) is True and s.directive_state("c1", a) == "taken"


def test_a_call_s_escalations_are_read_by_the_call_id_index_on_an_old_database_too(tmp_path):
    """The customer chat stream reads person_state every half second under the lock: open_escalation_of and last_of_call."""
    p = str(tmp_path / "old.db")
    c = conn_at(p)
    c.execute("CREATE TABLE escalations(eid TEXT PRIMARY KEY, call_id TEXT, state TEXT, queued_at REAL)")
    c.close()
    s = EscalationStore(conn_at(p))
    for sql in ("SELECT * FROM escalations WHERE call_id = ? AND state IN ('queued','offered','connecting','live')",
                "SELECT * FROM escalations WHERE call_id = ? ORDER BY queued_at DESC LIMIT 1"):
        plan = " ".join(str(r[3]) for r in s.conn.execute("EXPLAIN QUERY PLAN " + sql, ("c1",)))
        assert "USING INDEX esc_call_id" in plan and "TEMP B-TREE" not in plan, plan


def test_reads_by_owner_use_an_index_and_the_index_is_added_to_an_old_database(tmp_path):
    p = str(tmp_path / "old.db")
    c = conn_at(p)
    c.execute("""CREATE TABLE escalations(eid TEXT PRIMARY KEY, call_id TEXT, kind TEXT, qid TEXT, state TEXT,
        priority TEXT, trigger TEXT, reason TEXT, queued_at REAL, offered_to TEXT, offer_expires REAL, owner TEXT,
        accepted_at REAL, connect_deadline REAL, live_at REAL, ended_at REAL, outcome TEXT, declined_by TEXT,
        attachment TEXT, snapshot TEXT, max_wait_at REAL, last_directive_at REAL, media_lost_since REAL)""")
    c.commit()
    c.close()
    s = EscalationStore(conn_at(p))
    EscalationStore(s.conn)
    plan = lambda sql: " ".join(r[-1] for r in s.conn.execute("EXPLAIN QUERY PLAN " + sql, ("ann",)))  # noqa: E731
    for sql in ("SELECT * FROM escalations WHERE owner=? AND state IN ('connecting','live') ORDER BY queued_at DESC LIMIT 1",
                "SELECT eid FROM escalations WHERE owner = ?"):
        assert "USING INDEX esc_owner" in plan(sql), plan(sql)


def test_all_open_skips_a_row_whose_json_no_longer_parses_and_lists_the_rest(tmp_path):
    s = EscalationStore(conn_at(tmp_path / "s.db"))
    s.put(esc("e1"))
    s.put(esc("e2", call_id="c2"))
    s.conn.execute("UPDATE escalations SET snapshot='{not json' WHERE eid='e1'")
    assert [e.eid for e in s.all_open()] == ["e2"]


def test_the_schema_version_is_read_and_older_databases_are_stepped_up(tmp_path):
    p = tmp_path / "old.db"
    c = conn_at(p)
    EscalationStore(c)
    c.execute("ALTER TABLE directives DROP COLUMN author")
    c.execute("ALTER TABLE directives DROP COLUMN taken")
    c.execute("UPDATE schema_version SET version = 1")
    s = EscalationStore(conn_at(p))
    assert {"taken", "author"} <= {r[1] for r in s.conn.execute("PRAGMA table_info(directives)")}
    assert s.conn.execute("SELECT version FROM schema_version").fetchall() == [(store_mod.SCHEMA_VERSION,)]


def test_a_database_newer_than_the_code_is_refused(tmp_path):
    p = tmp_path / "new.db"
    c = conn_at(p)
    EscalationStore(c)
    c.execute("UPDATE schema_version SET version = ?", (store_mod.SCHEMA_VERSION + 1,))
    with pytest.raises(EscalationUnavailable, match="newer"):
        EscalationStore(conn_at(p))
