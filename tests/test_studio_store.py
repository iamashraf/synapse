import json
import sqlite3
import threading
from pathlib import Path

import pytest

from synapse.studio import store as store_mod
from synapse.studio.blocks.common import canonical_json, version_sha
from synapse.studio.store import RevConflict, Store, StoreError

BODY = {"title": "one", "n": 1}


@pytest.fixture
def st(tmp_path):
    s = Store(tmp_path / "studio.db")
    yield s
    s.close()


def test_create_then_put_increments_rev(st):
    d = st.create_draft("agent", "alpha", BODY, actor="u1")
    assert d.rev == 1 and d.last_validation is None
    d2 = st.put_draft("agent", "alpha", {"title": "two"}, expected_rev=1, actor="u2")
    assert d2.rev == 2 and d2.body == {"title": "two"} and d2.updated_by == "u2"
    assert st.get_draft("agent", "alpha") == d2


def test_stale_rev_refused(st):
    st.create_draft("agent", "alpha", BODY, actor="u1")
    st.put_draft("agent", "alpha", BODY, expected_rev=1, actor="u1")
    with pytest.raises(RevConflict) as e:
        st.put_draft("agent", "alpha", BODY, expected_rev=1, actor="u1")
    assert e.value.current_rev == 2


def test_two_threads_one_wins(st):
    st.create_draft("agent", "alpha", BODY, actor="u1")
    gate, out = threading.Barrier(2), []

    def go(i):
        gate.wait()
        try:
            st.put_draft("agent", "alpha", {"i": i}, expected_rev=1, actor="u1")
            out.append("ok")
        except RevConflict:
            out.append("conflict")

    ts = [threading.Thread(target=go, args=(i,)) for i in range(2)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert sorted(out) == ["conflict", "ok"]


def test_create_existing_name_refused(st):
    st.create_draft("agent", "alpha", BODY, actor="u1")
    with pytest.raises(StoreError) as e:
        st.create_draft("agent", "alpha", BODY, actor="u1")
    assert e.value.code == "exists"
    st.add_version("agent", "beta", BODY, parent=None, locks=None, compiled_sha256=None, actor="u1")
    with pytest.raises(StoreError) as e:
        st.create_draft("agent", "beta", BODY, actor="u1")
    assert e.value.code == "exists"


def test_delete_draft(st):
    st.create_draft("agent", "alpha", BODY, actor="u1")
    with pytest.raises(RevConflict):
        st.delete_draft("agent", "alpha", expected_rev=9, actor="u1")
    st.delete_draft("agent", "alpha", expected_rev=1, actor="u1")
    assert st.get_draft("agent", "alpha") is None
    with pytest.raises(StoreError) as e:
        st.delete_draft("agent", "alpha", expected_rev=1, actor="u1")
    assert e.value.code == "not_found"


def add(st, name="alpha", body=BODY, **kw):
    return st.add_version("agent", name, body, parent=kw.pop("parent", None), locks=kw.pop("locks", None),
                          compiled_sha256=None, actor="u1")


def test_add_version_numbers_v001_v002(st):
    a, b = add(st), add(st, body={"title": "two"}, parent="v001")
    assert (a.version, b.version) == ("v001", "v002")
    assert a.state == "candidate" and a.disabled is False and b.parent == "v001"
    assert st.get_version("agent", "alpha", "v002") == b
    assert st.get_version("agent", "alpha", "v003") is None


def test_version_row_is_immutable_in_sql(st):
    add(st)
    for col in ("body", "sha256", "locks", "parent", "created_by", "compiled_sha256", "version", "name", "kind", "created_at"):
        with pytest.raises(sqlite3.DatabaseError):
            st._db.execute(f"UPDATE versions SET {col}='x' WHERE name='alpha'")
    st._db.execute("UPDATE versions SET state='rejected' WHERE name='alpha'")


def test_delete_version_not_possible_through_api(st):
    add(st)
    assert not [m for m in dir(st) if "delete" in m and "version" in m]
    with pytest.raises(sqlite3.DatabaseError):
        st._db.execute("DELETE FROM versions")


def test_one_active_per_name_index(st):
    add(st), add(st)
    st._db.execute("UPDATE versions SET state='active' WHERE version='v001'")
    with pytest.raises(sqlite3.IntegrityError):
        st._db.execute("UPDATE versions SET state='active' WHERE version='v002'")
    assert st.active_version("agent", "alpha").version == "v001"
    assert [v.version for v in st.all_active()] == ["v001"]


def test_body_over_64kib_refused(st):
    with pytest.raises(StoreError) as e:
        st.create_draft("agent", "alpha", {"t": "x" * 70000}, actor="u1")
    assert e.value.code == "limit"
    with pytest.raises(StoreError) as e:
        add(st, body={"t": "x" * 70000})
    assert e.value.code == "limit"


@pytest.mark.parametrize("name", ["a'; DROP TABLE versions;--", "Bad", "1a", "", "a" * 33, "a b"])
def test_bad_name_and_version_refused_before_sql(st, name):
    with pytest.raises(StoreError) as e:
        st.create_draft("agent", name, BODY, actor="u1")
    assert e.value.code == "invalid"
    with pytest.raises(StoreError):
        st.get_version("agent", "alpha", name)
    with pytest.raises(StoreError):
        st.get_draft("nokind", "alpha")


def test_sql_injection_in_name_is_refused(st):
    add(st)
    with pytest.raises(StoreError):
        st.get_draft("agent", "a'; DROP TABLE versions;--")
    assert st.get_version("agent", "alpha", "v001")


def names(n):
    return [f"n{chr(97 + i // 26)}{chr(97 + i % 26)}" for i in range(n)]


def test_pagination_is_stable_and_complete(st):
    want = names(250)
    for n in want:
        st.create_draft("agent", n, BODY, actor="u1")
    got, after, pages = [], None, 0
    while True:
        p = st.list_drafts("agent", after=after, limit=100)
        got += [d.name for d in p.items]
        pages += 1
        after = p.next
        if after is None:
            break
    assert pages == 3 and got == sorted(want) and len(set(got)) == 250


def test_version_pagination(st):
    for _ in range(5):
        add(st)
    p = st.list_versions("agent", "alpha", after=None, limit=2)
    assert [v.version for v in p.items] == ["v001", "v002"] and p.next
    p = st.list_versions("agent", "alpha", after=p.next, limit=10)
    assert [v.version for v in p.items] == ["v003", "v004", "v005"] and p.next is None


@pytest.mark.parametrize("cur", ["!!!", "bm90IGEgbmFtZQ", "QQ", "x" * 200, ""])
def test_bad_cursor_refused(st, cur):
    with pytest.raises(StoreError) as e:
        st.list_drafts("agent", after=cur, limit=10)
    assert e.value.code == "not_found"


def test_limit_clamped(st):
    for n in names(120):
        st.create_draft("agent", n, BODY, actor="u1")
    assert len(st.list_drafts("agent", after=None, limit=10_000).items) == 100
    assert len(st.list_drafts("agent", after=None, limit=0).items) == 1
    assert len(st.list_drafts("agent", after=None, limit=-5).items) == 1


def test_reopen_keeps_data_and_wal(tmp_path):
    p = tmp_path / "s.db"
    s = Store(p)
    s.create_draft("agent", "alpha", BODY, actor="u1")
    v = add(s)
    s.meta_set("k", "v")
    s.close()
    s = Store(p)
    assert s.get_draft("agent", "alpha").body == BODY and s.get_version("agent", "alpha", "v001") == v
    assert s.meta_get("k") == "v" and s.meta_get("none") is None
    assert s._db.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    assert s._db.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    s.close()


def test_body_is_stored_canonically(st):
    add(st, body={"z": 1, "a": [2, 1]})
    raw = st._db.execute("SELECT body FROM versions").fetchone()[0]
    assert raw.encode() == canonical_json({"z": 1, "a": [2, 1]})


def test_version_sha_equals_version_sha_function_of_dump_with_defaults(st):
    full = {"title": "x", "opt": None, "n": 0}
    a = add(st, "one", body=full, locks={"x": "y"})
    b = add(st, "two", body=dict(reversed(full.items())))
    assert a.sha256 == version_sha(full, {"x": "y"}) and a.locks == {"x": "y"}
    assert b.sha256 == version_sha(full, None)
    assert a.sha256 != b.sha256


def test_migrations_apply_in_order_and_are_idempotent(tmp_path, monkeypatch):
    seen, n = [], len(store_mod.MIGRATIONS)
    monkeypatch.setattr(store_mod, "MIGRATIONS", [*store_mod.MIGRATIONS, lambda c: seen.append(2)])
    s = Store(tmp_path / "s.db")
    assert s.meta_get("schema_version") == str(n + 1) and seen == [2]
    s.close()
    Store(tmp_path / "s.db").close()
    assert seen == [2]


def test_open_older_db_upgrades_keeping_rows(tmp_path, monkeypatch):
    p = tmp_path / "s.db"
    s = Store(p)
    s.create_draft("agent", "alpha", BODY, actor="u1")
    s.close()
    ddl = lambda c: c.execute("CREATE TABLE extra(a)")
    monkeypatch.setattr(store_mod, "MIGRATIONS", [*store_mod.MIGRATIONS, ddl])
    s = Store(p)
    assert s.get_draft("agent", "alpha").body == BODY
    assert s._db.execute("SELECT count(*) FROM extra").fetchone()[0] == 0
    s.close()


def test_failed_migration_rolls_back(tmp_path, monkeypatch):
    p = tmp_path / "s.db"
    Store(p).close()
    n = len(store_mod.MIGRATIONS)

    def bad(c):
        c.execute("CREATE TABLE half(a)")
        raise RuntimeError("boom")

    monkeypatch.setattr(store_mod, "MIGRATIONS", [*store_mod.MIGRATIONS, bad])
    with pytest.raises(RuntimeError):
        Store(p)
    monkeypatch.undo()
    s = Store(p)
    assert s.meta_get("schema_version") == str(n)
    assert not s._db.execute("SELECT 1 FROM sqlite_master WHERE name='half'").fetchall()


def test_newer_db_than_code_refused(tmp_path):
    p = tmp_path / "s.db"
    s = Store(p)
    s.meta_set("schema_version", "99")
    s.close()
    with pytest.raises(StoreError) as e:
        Store(p)
    assert e.value.code == "state"


def test_clock_is_injected(tmp_path):
    from datetime import UTC, datetime
    s = Store(tmp_path / "s.db", clock=lambda: datetime(2030, 1, 2, 3, 4, 5, tzinfo=UTC))
    assert s.create_draft("agent", "alpha", BODY, actor="u1").updated_at == "2030-01-02T03:04:05+00:00"
    s.close()


def _old_rows(p):
    """A draft and a version written before editors existed."""
    db = sqlite3.connect(p)
    db.execute("INSERT INTO drafts VALUES ('agent','alpha',1,?,'u1','t',NULL)", (json.dumps(BODY),))
    db.execute("INSERT INTO versions VALUES ('agent','one','v001',NULL,?,?,NULL,NULL,'candidate',NULL,0,'u1','t')",
               ("a" * 64, json.dumps(BODY)))
    db.commit()
    db.close()


def test_v2_migration_upgrades_a_database_made_by_the_previous_migration(tmp_path, monkeypatch):
    p = tmp_path / "s.db"
    with monkeypatch.context() as m:
        m.setattr(store_mod, "MIGRATIONS", store_mod.MIGRATIONS[:1])
        s = Store(p)
        assert s.meta_get("schema_version") == "1"
        s.close()
    _old_rows(p)
    s = Store(p)
    v = s.get_version("agent", "one", "v001")
    assert s.meta_get("schema_version") == str(len(store_mod.MIGRATIONS)) and len(store_mod.MIGRATIONS) >= 2
    assert s.get_draft("agent", "alpha").body == BODY and v.body == BODY and v.editors == ()
    assert s.approvals("agent", "one", "v001") == [] and s.get_gate("agent", "one", "v001") is None
    assert s.transitions("agent", "one") == []
    s.close()


def test_approval_and_transition_rows_cannot_be_changed_in_sql(st):
    from synapse.studio.approval import ApprovalRow
    add(st, "one")
    st.add_approval("agent", "one", "v001", ApprovalRow("u1", "browser", "approve", 1.0, 1.0, "a" * 64, None))
    for sql in ("UPDATE approvals SET approver='x'", "DELETE FROM approvals"):
        with pytest.raises(sqlite3.DatabaseError):
            st._db.execute(sql)
    st.add_transition("agent", "one", "v001", None, "candidate", "submit", "u1", None)
    for sql in ("UPDATE transitions SET actor='x'", "DELETE FROM transitions"):
        with pytest.raises(sqlite3.DatabaseError):
            st._db.execute(sql)


def test_v3_migration_adds_idempotency_to_a_database_made_by_v2(tmp_path, monkeypatch):
    p = tmp_path / "s.db"
    with monkeypatch.context() as m:
        m.setattr(store_mod, "MIGRATIONS", store_mod.MIGRATIONS[:2])
        s = Store(p)
        assert s.meta_get("schema_version") == "2"
        s.close()
    _old_rows(p)
    s = Store(p)
    assert s.meta_get("schema_version") == str(len(store_mod.MIGRATIONS)) and len(store_mod.MIGRATIONS) >= 3
    assert s.get_draft("agent", "alpha").body == BODY
    assert s.idem_claim("u|POST /x", "k", "b" * 64, 100.0, since=50.0, pending_since=50.0) is None
    s.idem_finish("u|POST /x", "k", 200, "{}")
    assert s.idem_claim("u|POST /x", "k", "b" * 64, 100.0, since=50.0, pending_since=50.0) == ("b" * 64, 200, "{}")
    assert s.idem_claim("u|POST /x", "k", "b" * 64, 200.0, since=150.0, pending_since=150.0) is None


def test_v9_migration_adds_the_test_pointer_to_a_database_made_by_v8(tmp_path, monkeypatch):
    p = tmp_path / "s.db"
    with monkeypatch.context() as m:
        m.setattr(store_mod, "MIGRATIONS", store_mod.MIGRATIONS[:8])
        s = Store(p)
        add(s, "one")
        assert s.meta_get("schema_version") == "8"
        s.close()
    s = Store(p)
    assert s.meta_get("schema_version") == str(len(store_mod.MIGRATIONS)) and len(store_mod.MIGRATIONS) >= 9
    assert s.test_pointer("agent", "one") is None
    s.set_test_pointer("agent", "one", "v001", "a" * 64, actor="u1")
    t = s.test_pointer("agent", "one")
    assert (t.version, t.sha256, t.promoted_by) == ("v001", "a" * 64, "u1")
    s.close()


def test_test_pointer_moves_and_is_test_only(st):
    add(st)
    add(st, body={"title": "two"})
    st.set_test_pointer("agent", "alpha", "v001", "a" * 64, actor="u1")
    st.set_test_pointer("agent", "alpha", "v002", "b" * 64, actor="u2")
    assert st.test_pointer("agent", "alpha").version == "v002"
    with pytest.raises(sqlite3.IntegrityError):
        st._db.execute("INSERT INTO studio_env (kind, name, env, version, sha256, promoted_by, at) VALUES ('agent','alpha','live','v001','a','u','t')")
    with pytest.raises(sqlite3.IntegrityError):
        st.set_test_pointer("agent", "alpha", "v009", "a" * 64, actor="u1")


def test_create_draft_reopen_after_the_draft_was_deleted(st):
    st.create_draft("agent", "alpha", BODY, actor="u1")
    add(st)
    st.delete_draft("agent", "alpha", expected_rev=1, actor="u1")
    with pytest.raises(StoreError):
        st.create_draft("agent", "alpha", BODY, actor="u2")
    d = st.create_draft("agent", "alpha", BODY, actor="u2", reopen=True, also_editors=("u1",))
    assert d.rev == 1 and d.editors == ("u1", "u2")
    with pytest.raises(StoreError):
        st.create_draft("agent", "alpha", BODY, actor="u2", reopen=True)


def test_objects_lists_every_kind_and_name_with_a_draft_or_a_version(st):
    st.create_draft("tool", "zed", BODY, actor="u1")
    st.create_draft("agent", "alpha", BODY, actor="u1")
    add(st, "alpha")
    add(st, "beta")
    assert st.objects() == [("agent", "alpha"), ("agent", "beta"), ("tool", "zed")]
    add(st, "alpha")
    assert st.latest_version("agent", "alpha").version == "v002" and st.latest_version("tool", "zed") is None


def test_v10_migration_keeps_the_test_pointer(tmp_path, monkeypatch):
    p = tmp_path / "s.db"
    with monkeypatch.context() as m:
        m.setattr(store_mod, "MIGRATIONS", store_mod.MIGRATIONS[:9])
        s = Store(p)
        add(s, "one")
        s._db.execute("INSERT INTO studio_env VALUES ('agent','one','test','v001',?,'u1','t')", ("a" * 64,))
        s.close()
    s = Store(p)
    t = s.test_pointer("agent", "one")
    assert (t.version, t.sha256, t.promoted_by) == ("v001", "a" * 64, "u1")
    assert tuple(s._db.execute("SELECT share, calls FROM studio_env").fetchone()) == (0, "[]")
    s.close()


def test_v14_migration_gives_an_existing_assistant_session_no_compaction(tmp_path, monkeypatch):
    from synapse.studio.assistant.store import AssistantStore
    p = tmp_path / "s.db"
    with monkeypatch.context() as m:
        m.setattr(store_mod, "MIGRATIONS", store_mod.MIGRATIONS[:13])
        s = Store(p)
        sid = AssistantStore(s).create_session("adm-0101", "admin").id
        assert s.meta_get("schema_version") == "13"
        s.close()
    s = Store(p)
    assert s.meta_get("schema_version") == str(len(store_mod.MIGRATIONS)) and len(store_mod.MIGRATIONS) >= 14
    assert AssistantStore(s).compacted_through(sid) == 0
    s.close()
