import sqlite3
from types import SimpleNamespace

import pytest

from synapse.mcpserver.app import run_sql


def spec(query):
    return SimpleNamespace(query=query, timeout=2.0, own=False)


@pytest.fixture
def path(tmp_path):
    p = str(tmp_path / "d.db")
    db = sqlite3.connect(p)
    db.execute("CREATE TABLE t (x INTEGER)")
    db.execute("INSERT INTO t VALUES (1)")
    db.commit()
    db.close()
    return p


def test_select_and_update_still_run(path):
    assert run_sql(path, spec("SELECT x FROM t WHERE x = :x"), {"x": 1}, None, False) == [{"x": 1}]
    run_sql(path, spec("UPDATE t SET x = 2"), {}, None, True)
    assert run_sql(path, spec("SELECT x FROM t"), {}, None, False) == [{"x": 2}]


@pytest.mark.parametrize("sql", ["ATTACH DATABASE ':memory:' AS o", "PRAGMA journal_mode", "DROP TABLE t", "CREATE TABLE u (y)",
                                 "VACUUM INTO '/tmp/x.db'"])
def test_anything_but_row_access_is_denied(path, sql):
    with pytest.raises(sqlite3.DatabaseError):
        run_sql(path, spec(sql), {}, None, True)
