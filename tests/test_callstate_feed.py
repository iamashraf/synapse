import sqlite3
import sys
import types

import pytest
from fastapi import FastAPI, Header, HTTPException
from fastapi.testclient import TestClient

from synapse.callstate.ctx import Ctx
from synapse.callstate.store import Store


def ev(i, call_id="c1", trace_id="t1", data=None):
    return {"call_id": call_id, "trace_id": trace_id, "at": f"2026-01-01T00:00:{i:02d}Z", "kind": "k",
            "data": data if data is not None else {"i": i}}


def _stub(monkeypatch, mode="ok"):
    def staff_auth(ctx):
        def dep(x_staff_token: str | None = Header(None)):
            if mode == "503":
                raise HTTPException(503, "no staff secret")
            if x_staff_token != "good":
                raise HTTPException(403, "forbidden")
        return dep
    mod = types.ModuleType("synapse.callstate.staff_auth")
    mod.staff_auth = staff_auth
    monkeypatch.setitem(sys.modules, "synapse.callstate.staff_auth", mod)


def _client(tmp_path, monkeypatch, mode="ok", stored_trace=None, lock=None):
    _stub(monkeypatch, mode)
    from synapse.callstate.feed import router
    store = Store(str(tmp_path / "s.db"))
    nope = lambda *a, **k: None  # noqa: E731
    ctx = Ctx(store=store, mutate=nope, worker_call=nope, fresh=nope, fresh_all=nope, flow_view=nope, audit=nope,
              wall=lambda: 0.0, gate=nope, check_caller=nope, stored_trace=stored_trace or nope, **({"lock": lock} if lock else {}))
    app = FastAPI()
    app.include_router(router(ctx))
    return TestClient(app), store


H = {"X-Staff-Token": "good"}


@pytest.fixture
def cs(tmp_path, monkeypatch):
    return _client(tmp_path, monkeypatch)


def test_paging_next_and_item_shape(cs):
    c, s = cs
    s.add_events([ev(i) for i in range(1, 6)])
    r = c.get("/staff/events?after=0&limit=2", headers=H)
    assert r.status_code == 200
    b = r.json()
    assert [i["seq"] for i in b["items"]] == [1, 2] and b["next"] == 2 and b["gap"] is False
    assert set(b["items"][0]) == {"seq", "id", "trace_id", "trace_span", "at", "kind", "data"} and b["items"][0]["id"] == "c1"
    b = c.get("/staff/events?after=2&limit=10", headers=H).json()
    assert [i["seq"] for i in b["items"]] == [3, 4, 5] and b["next"] == 5
    b = c.get("/staff/events?after=5", headers=H).json()
    assert b == {"items": [], "next": 5, "gap": False}


def test_gap(cs):
    c, s = cs
    s.add_events([ev(i) for i in range(1, 6)])
    with s.tx():
        s.conn.execute("DELETE FROM call_events WHERE seq < 4")
    assert c.get("/staff/events?after=0", headers=H).json()["gap"] is False
    assert c.get("/staff/events?after=3", headers=H).json()["gap"] is False
    b = c.get("/staff/events?after=1", headers=H).json()
    assert b["gap"] is True and [i["seq"] for i in b["items"]] == [4, 5]


def test_after_omitted_is_from_now(cs):
    c, s = cs
    assert c.get("/staff/events", headers=H).json() == {"items": [], "next": 0, "gap": False}
    s.add_events([ev(1), ev(2)])
    assert c.get("/staff/events", headers=H).json() == {"items": [], "next": 2, "gap": False}


@pytest.mark.parametrize("q", ["limit=0", "limit=501", "after=-1", "after=x"])
def test_bounds_422_and_no_echo(cs, q):
    c, _ = cs
    r = c.get(f"/staff/events?{q}", headers=H)
    assert r.status_code == 422 and r.json() == {"detail": "invalid query"}


def test_limit_bounds_accepted(cs):
    c, _ = cs
    assert c.get("/staff/events?after=0&limit=1", headers=H).status_code == 200
    assert c.get("/staff/events?after=0&limit=500", headers=H).status_code == 200


def test_odd_ids_unchanged_and_data_as_stored(cs):
    c, s = cs
    odd, tr = 'c"<1>\né/..', "t r;%00'"
    s.add_events([ev(1, call_id=odd, trace_id=tr, data={"text": "my PIN is [masked]", "n": [1, None]})])
    it = c.get("/staff/events?after=0", headers=H).json()["items"][0]
    assert it["id"] == odd and it["trace_id"] == tr
    assert it["data"] == {"text": "my PIN is [masked]", "n": [1, None]}
    assert "call_id" not in it


def test_nothing_added_beyond_stored(cs):
    c, s = cs
    s.add_events([ev(1, data={"k": "v"})])
    r = c.get("/staff/events?after=0&secret=hunter2", headers={**H, "Authorization": "Bearer w0rker"})
    assert r.json()["items"][0]["data"] == {"k": "v"}
    assert "hunter2" not in r.text and "w0rker" not in r.text and "good" not in r.text


def test_403_from_dependency(cs):
    c, _ = cs
    assert c.get("/staff/events?after=0").status_code == 403
    assert c.get("/staff/events?after=0", headers={"X-Staff-Token": "bad"}).status_code == 403


def test_503_from_dependency(tmp_path, monkeypatch):
    c, _ = _client(tmp_path, monkeypatch, "503")
    assert c.get("/staff/events?after=0", headers=H).status_code == 503


def test_store_error_is_503(cs):
    c, s = cs
    s.conn.execute("DROP TABLE call_events")
    for q in ("after=0", ""):
        r = c.get(f"/staff/events?{q}", headers=H)
        assert r.status_code == 503 and r.json() == {"detail": "state unavailable"}


def test_concurrent_pollers_share_one_connection_safely(cs):
    """The console and the observer poll at the same moment; the sync route runs both on threadpool threads over one
    SQLite connection, which must not interleave (it answered 503/500 and could hand one poller the other's rows)."""
    from concurrent.futures import ThreadPoolExecutor
    c, s = cs
    s.add_events([ev(i) for i in range(1, 51)])

    def poll(after):
        r = c.get(f"/staff/events?after={after}&limit=500", headers=H)
        return r.status_code, [i["seq"] for i in r.json()["items"]] if r.status_code == 200 else None

    with ThreadPoolExecutor(8) as pool:
        got = list(pool.map(poll, [i % 50 for i in range(800)]))
    assert all(code == 200 and seqs == list(range(after + 1, 51)) for after, (code, seqs) in zip([i % 50 for i in range(800)], got))


def test_an_item_names_its_calls_stored_root_span_only_under_the_same_trace(tmp_path, monkeypatch):
    """The observer hangs its spans on this root: a call with no stored root, or another trace, names none."""
    roots = {"c1": ("t1", "d" * 16), "c2": ("t9", "e" * 16), "c3": ("t3", None)}
    c, s = _client(tmp_path, monkeypatch, stored_trace=roots.get)
    s.add_events([ev(1), ev(2, call_id="c2", trace_id="t2"), ev(3, call_id="c3", trace_id="t3"), ev(4, call_id="c4")])
    items = c.get("/staff/events?after=0", headers=H).json()["items"]
    assert [(i["id"], i["trace_span"]) for i in items] == [("c1", "d" * 16), ("c2", None), ("c3", None), ("c4", None)]


def test_roots_are_read_under_the_shared_connection_lock_while_pollers_race(tmp_path, monkeypatch):
    """The root lookup probes the shared connection (store.trace_of for an ended call): it must hold ctx.lock like the row
    read, or one poller's probe runs inside another thread's open transaction."""
    from concurrent.futures import ThreadPoolExecutor
    import threading
    owned, lock = [], threading.RLock()
    c, s = _client(tmp_path, monkeypatch, stored_trace=lambda cid: owned.append(lock._is_owned()) or ("t1", "d" * 16), lock=lock)
    s.add_events([ev(i, call_id=f"c{i % 5}") for i in range(1, 21)])
    with ThreadPoolExecutor(8) as pool:
        codes = list(pool.map(lambda a: c.get(f"/staff/events?after={a}", headers=H).status_code, [i % 20 for i in range(200)]))
    assert set(codes) == {200} and owned and all(owned)
