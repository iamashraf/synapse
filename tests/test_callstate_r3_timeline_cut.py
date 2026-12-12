"""callstate-2:M4: the graph timeline keeps the newest rows, and says when older ones were left out."""
import json
import sqlite3

from synapse.callstate import graphexec
from synapse.callstate.store import EVENTS


def _conn(n):
    conn = sqlite3.connect(":memory:")
    conn.execute(EVENTS)
    for i in range(n):
        node = "__init__" if i == 0 else f"n{i}"
        d = {"thread": "t", "node": node, "reducers": {}, "delta": {"seq": i}}
        conn.execute("INSERT INTO call_events(call_id, trace_id, at, kind, data) VALUES('c', NULL, ?, 'call.delta', ?)",
                     (f"2026-01-01T00:00:{i:02d}Z", json.dumps(d)))
    return conn


def test_a_long_call_shows_its_newest_rows_and_says_so():
    rows, cut = graphexec.timeline_cut(_conn(6), "c", limit=3)
    assert cut and [r["delta"]["seq"] for r in rows] == [3, 4, 5] and all(r.get("partial") for r in rows)


def test_a_short_call_is_whole_and_timeline_keeps_its_list_shape():
    conn = _conn(3)
    assert graphexec.timeline_cut(conn, "c", limit=3)[1] is False
    assert [r["delta"]["seq"] for r in graphexec.timeline(conn, "c", limit=3)] == [0, 1, 2]
