"""Erasure and retention across every memory layer: the byte-scan canary over the whole data dir,
which setting clears which file, the tombstone, and the 90-day fact sweep."""
import json
import sqlite3
from datetime import timedelta

import pytest

from synapse.memory import app as memory_app
from synapse.memory.mem0_store import Mem0Store
from tests.test_memory import auth, save
from tests.test_memory_layers import CANARY, STAFF, add_fact, claim, end_call, env, fact_map, facts, result, scan  # noqa: F401

QDRANT = "mem0/qdrant/collection/facts/storage.sqlite"


def forget(c, route):
    r = c.delete("/calls/a/memory", headers=auth("a")) if route == "call" else c.delete("/customers/C1001/memory", headers=STAFF)
    assert r.status_code == 200
    return r.json()["deleted"]


def plant(c, data):
    """The canary in every layer: a transcript, a summary (and its episode), a fact added then updated, a Mem0 point no
    map row names, and a running checkpoint. Then check it is really there, file by file."""
    end_call(c, text=f"caller: my dog is called {CANARY}")
    save(c, "e", f"The caller's dog {CANARY} was mentioned.", kind="summary")
    result(c, claim(c).json(), [{"op": "add", "text": f"Has a dog called {CANARY}"}])
    (fid,) = fact_map(data)
    save(c, "a", f"caller: {CANARY} is old now")
    result(c, claim(c).json(), [{"op": "update", "id": fid, "text": f"The dog {CANARY} is old"}])
    orphan = c.app.state.store().add("C1001", f"Orphan point about {CANARY}", "x", "strong_verified")
    assert c.put("/calls/a/checkpoint", json={"text": f"caller: {CANARY} checkpoint"}, headers=auth("a")).status_code == 200
    save(c, "b", "caller: hello")
    result(c, claim(c).json(), [{"op": "add", "text": "Lives in Leeds"}])
    assert orphan in c.app.state.store().ids() and orphan not in fact_map(data)
    present = scan(data, CANARY)
    assert "m.db" in present and QDRANT in present and "mem0/history.db" not in present, present


@pytest.mark.parametrize("route", ["call", "staff"])
def test_canary_is_gone_from_every_file_after_forget(env, route):
    c, _, _, data = env
    plant(c, data)
    assert forget(c, route) == 7  # 2 transcripts, 1 summary, 2 episodes, 1 checkpoint, 1 fact (the orphan is not counted)
    assert scan(data, CANARY) == [], "canary left in the data dir"
    assert [f["text"] for f in facts(c, "b")] == ["Lives in Leeds"]
    assert c.get("/calls/a/recall", headers=auth("a")).json() == {"untrusted": True, "source": "memory", "episodes": [], "facts": []}


class _NoSecureDelete(sqlite3.Connection):
    def execute(self, sql, *a):
        return super().execute("PRAGMA secure_delete=OFF" if sql == "PRAGMA secure_delete=ON" else sql, *a)


def _mutate(monkeypatch, data, what):
    """Switch one erasure layer off. memory.db has no VACUUM fallback; Mem0's two files do, so each of their settings is
    proved with the VACUUM stubbed (secure_delete is the layer, VACUUM the fallback)."""
    if what == "memory.db secure_delete":
        real = sqlite3.connect
        monkeypatch.setattr(memory_app.sqlite3, "connect", lambda p, *a, **k: real(
            p, *a, **({"factory": _NoSecureDelete} if str(p).endswith("m.db") else {}), **k))
    if what in ("history.db secure_delete", "storage.sqlite secure_delete", "vacuum"):
        monkeypatch.setattr(Mem0Store, "vacuum", lambda self: None)
    if what in ("history.db secure_delete", "storage.sqlite secure_delete"):
        off = 0 if what.startswith("history") else 1
        init = Mem0Store.__init__

        def weak(self, *a, **k):
            init(self, *a, **k)
            self._connections()[off].execute("PRAGMA secure_delete=OFF")
        monkeypatch.setattr(Mem0Store, "__init__", weak)


@pytest.mark.parametrize("what,clean", [
    ("memory.db secure_delete", False), ("fts5 secure-delete", False),
    ("history.db secure_delete", False), ("storage.sqlite secure_delete", False),
    ("vacuum", True),
])
def test_each_erasure_layer(tmp_path, monkeypatch, what, clean):
    from fastapi.testclient import TestClient

    from synapse.memory.app import create_app
    from tests.test_mem0_store import WordEmbedder
    from tests.test_memory import Clock, FakeCallState
    (tmp_path / "staff").write_text("s" * 40)
    (tmp_path / "staff").chmod(0o600)
    monkeypatch.setenv("STAFF_TOKEN_FILE", str(tmp_path / "staff"))
    _mutate(monkeypatch, tmp_path / "data", what)
    cs = FakeCallState()
    cs.extra = {"episode": {"intent": "lost card", "done": [], "pending": [], "ended_reason": "hangup"}}
    app = create_app(cs, str(tmp_path / "data" / "m.db"), now=Clock(), embedder=WordEmbedder(), job_token="job-token")
    if what == "fts5 secure-delete":
        with sqlite3.connect(tmp_path / "data" / "m.db") as db:
            db.execute("INSERT INTO mem(mem, rank) VALUES('secure-delete', 0)")
    c = TestClient(app)
    try:
        plant(c, tmp_path / "data")
        forget(c, "staff")
        assert (scan(tmp_path / "data", CANARY) == []) is clean, scan(tmp_path / "data", CANARY)
    finally:
        app.state.close()


def test_a_vacuum_failure_still_erases_fences_and_audits(env, monkeypatch, caplog):
    c, _, _, data = env
    plant(c, data)

    def full(self):
        raise sqlite3.OperationalError("database or disk is full")
    monkeypatch.setattr(Mem0Store, "vacuum", full)
    caplog.set_level("WARNING", "synapse.memory")
    assert forget(c, "staff") == 7
    assert scan(data, CANARY) == []
    rows = [json.loads(x) for x in (data / "audit.jsonl").read_text().splitlines()]
    assert rows[-1]["action"] == "forget_customer"
    assert c.put("/calls/a/checkpoint", json={"text": "x"}, headers=auth("a")).status_code == 409
    assert any("vacuum not done" in r.getMessage() for r in caplog.records)


def test_forget_during_a_queued_job_and_the_tombstone(env):
    c, clock, *_ = env
    add_fact(c, "Prefers email")
    save(c, "a", "caller: second call")
    late = claim(c).json()
    assert forget(c, "call") == 5
    assert result(c, late, [{"op": "add", "text": "Prefers chat"}]).status_code == 409
    clock.t += timedelta(hours=2)  # past the checkpoint fence: the tombstone still holds for old jobs
    assert facts(c) == []
    save(c, "a", "caller: a new call after the forget")
    assert result(c, claim(c).json(), [{"op": "add", "text": "Hard of hearing"}]).json()["applied"] == 1


def test_tombstone_alone_refuses_a_job_older_than_the_forget(env):
    """Defence in depth: erase() deletes queued jobs, so this job row is put back by hand (a restored backup, say)."""
    c, _, _, data = env
    end_call(c)
    job = claim(c).json()
    db = sqlite3.connect(data / "m.db")
    row = db.execute("SELECT * FROM jobs").fetchone()
    c.delete("/customers/C1001/memory", headers=STAFF)
    db.execute(f"INSERT INTO jobs VALUES({','.join('?' * len(row))})", row)
    db.commit()
    db.close()
    assert result(c, job, [{"op": "add", "text": "Prefers chat"}]).status_code == 409


def test_forget_audit_holds_counts_only(env):
    c, _, _, data = env
    add_fact(c, f"Has a dog called {CANARY}")
    c.delete("/customers/C1001/memory", headers=STAFF)
    rows = [json.loads(x) for x in (data / "audit.jsonl").read_text().splitlines()]
    assert rows[-1]["action"] == "forget_customer" and CANARY not in json.dumps(rows)


def test_fact_expires_after_90_days(env):
    c, clock, _, data = env
    add_fact(c, "Prefers email")
    clock.t += timedelta(days=89)
    assert c.app.state.sweep() == 0 and len(facts(c)) == 1
    clock.t += timedelta(days=2)
    assert c.app.state.sweep() == 1 and fact_map(data) == {} and c.app.state.store().ids() == set()
    rows = [json.loads(x) for x in (data / "audit.jsonl").read_text().splitlines()]
    assert {k: v for k, v in rows[-1].items() if k != "ts"} == {"action": "memory.retention", "count": 1}


def test_expired_fact_is_not_served_before_the_sweep(env):
    c, clock, *_ = env
    add_fact(c, "Prefers email")
    clock.t += timedelta(days=91)
    assert facts(c) == []
    save(c, "a", "caller: hi")
    assert claim(c).json()["facts"] == []


def test_update_resets_expiry(env):
    c, clock, _, data = env
    add_fact(c, "Prefers email")
    (fid,) = fact_map(data)
    clock.t += timedelta(days=60)
    save(c, "a", "caller: still email")
    result(c, claim(c).json(), [{"op": "update", "id": fid, "text": "Prefers email always"}])
    clock.t += timedelta(days=60)
    assert c.app.state.sweep() == 0 and [f["text"] for f in facts(c)] == ["Prefers email always"]


def test_tombstone_survives_sweep(env):
    c, clock, _, data = env
    end_call(c)
    job = claim(c).json()
    c.delete("/customers/C1001/memory", headers=STAFF)
    clock.t += timedelta(days=4000)
    c.app.state.sweep()
    save(c, "b", "caller: hi")
    with sqlite3.connect(data / "m.db") as db:
        assert db.execute("SELECT customer_id FROM erased").fetchall() == [("C1001",)]
    assert result(c, job, []).status_code == 409


def test_canary_gone_after_sweep(env):
    c, clock, _, data = env
    add_fact(c, f"Has a dog called {CANARY}")
    assert QDRANT in scan(data, CANARY)
    clock.t += timedelta(days=91)
    c.app.state.sweep()
    assert [p for p in scan(data, CANARY) if p.startswith("mem0/")] == []  # the transcript keeps its own retention


def test_an_exact_restatement_resets_expiry(env):
    """Claim hides an expired fact, so the extractor adds it again: the duplicate rule keeps one copy and its clock restarts."""
    c, clock, _, data = env
    add_fact(c, "Prefers email")
    clock.t += timedelta(days=91)
    save(c, "a", "caller: email please")
    job = claim(c).json()
    assert job["facts"] == []
    assert result(c, job, [{"op": "add", "text": "prefers email"}]).json() == {"applied": 0, "dropped": 1}
    assert c.app.state.sweep() == 0 and [f["text"] for f in facts(c)] == ["Prefers email"]


def test_a_transcript_saved_after_a_staff_forget_queues_no_job_and_no_episode(env):
    """The forget fence (1 hour): the forgotten call's own hang-up save lands after the erase; nothing may be extracted from it."""
    c, _, _, data = env
    assert c.delete("/customers/C1001/memory", headers=STAFF).status_code == 200
    end_call(c, text=f"caller: my dog is {CANARY}")
    assert claim(c).json() == {}
    with sqlite3.connect(data / "m.db") as db:
        assert db.execute("SELECT count(*) FROM episodes").fetchone() == (0,)
        assert db.execute("SELECT count(*) FROM jobs").fetchone() == (0,)


def test_a_transcript_saved_after_a_staff_forget_is_not_stored_or_recallable(env):
    c, _, _, data = env
    assert c.delete("/customers/C1001/memory", headers=STAFF).status_code == 200
    end_call(c, text=f"caller: my dog is {CANARY}")
    with sqlite3.connect(data / "m.db") as db:
        assert db.execute("SELECT count(*) FROM mem").fetchone() == (0,)


def test_the_callers_own_forget_fences_and_audits_too(env):
    c, _, _, data = env
    add_fact(c, "Prefers email")
    assert forget(c, "call") == 3
    assert c.put("/calls/a/checkpoint", json={"text": "x"}, headers=auth("a")).status_code == 409
    end_call(c)
    assert claim(c).json() == {}
    rows = [json.loads(x) for x in (data / "audit.jsonl").read_text().splitlines()]
    assert {k: v for k, v in rows[-1].items() if k != "ts"} == {"action": "forget_call", "customer_id": "C1001", "deleted": 3}


@pytest.mark.parametrize("route", ["call", "staff"])
def test_the_vacuum_runs_after_the_app_lock_is_released(env, monkeypatch, route):
    """One forget must not hold every call's checkpoint and recall for as long as two VACUUMs take."""
    import threading
    c, _, _, data = env
    plant(c, data)
    held, real = [], Mem0Store.vacuum

    def spy(self):
        got = []

        def probe():  # a second thread: the app lock is an RLock, so its owner always gets it
            got.append(c.app.state.lock.acquire(timeout=0.05))
            if got[0]:
                c.app.state.lock.release()
        t = threading.Thread(target=probe)
        t.start()
        t.join()
        held.append(not got[0])
        return real(self)
    monkeypatch.setattr(Mem0Store, "vacuum", spy)
    forget(c, route)
    assert held and not any(held)
