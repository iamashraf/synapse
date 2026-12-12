import fcntl

from flow_registry_fixtures import add, roots
from synapse.callstate import flowsnap
from synapse.flow import lock


def test_start_with_the_flows_lock_held_serves_no_flow_and_retries(tmp_path, monkeypatch):
    root, prompts = roots(tmp_path)
    add(root, prompts)
    real, rows = lock._flock, []
    monkeypatch.setattr(lock, "_flock", lambda fd, shared, timeout: real(fd, shared, 0.1))
    with open(root / ".lock", "a") as held:
        fcntl.flock(held, fcntl.LOCK_EX)
        flows = flowsnap.Flows(root, lambda *row: rows.append(row))
    assert flows.snapshot is None and flows.adopted()["verified"] is False and rows == [("flow_store", "refused", "lock busy")]
    assert flows._stamp is None  # never equal to a real stamp: the next check_reload tries again


def test_delete_threads_takes_the_calls_hops_and_no_look_alike(tmp_path):
    import sqlite3
    from synapse.callstate import graphexec
    db = sqlite3.connect(tmp_path / "g.db")
    for t in graphexec.TABLES:
        db.execute(f"CREATE TABLE {t}(thread_id TEXT)")
        db.executemany(f"INSERT INTO {t} VALUES(?)", [("a_b",), ("a_b/1",), ("axb",), ("axb/1",), ("a_bc",)])
    graphexec.delete_threads(db, "a_b")
    for t in graphexec.TABLES:
        assert sorted(r[0] for r in db.execute(f"SELECT thread_id FROM {t}")) == ["a_bc", "axb", "axb/1"], t
