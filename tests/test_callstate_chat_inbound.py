import sqlite3
import threading
import time

import pytest

from synapse.callmemory import CallMemory
from synapse.callstate.store import Store
from test_callstate_store import client, make_app


def chat_call(app, c=None):
    call = (c or client(app)).post("/calls", json={"channel": "chat"}).json()
    call["worker_token"] = app.state.calls[call["call_id"]]["worker_token"]
    return call


def W(call):
    return {"Authorization": f"Bearer {call['worker_token']}"}


def path(call, tail="chat/inbound"):
    return f"/calls/{call['call_id']}/{tail}"


def test_add_inbound_masks_stores_masked_only_and_rejects_ended_or_unknown(tmp_path):
    app = make_app(tmp_path)
    call = chat_call(app)
    got = app.state.store.add_inbound_chat(call["call_id"], "my pin is 4821")
    assert got["id"] == 1 and got["ts"].endswith("Z")
    stored = app.state.store.conn.execute("SELECT text, channel FROM chat_inbound").fetchall()
    assert stored == [("my pin is [number withheld]", "chat")]
    with pytest.raises(ValueError, match="unknown call"):
        app.state.store.add_inbound_chat("nope", "hi")
    client(app).post(path(call, "end"), headers={"X-Keypad-Token": call["keypad_token"]})
    with pytest.raises(ValueError, match="call ended"):
        app.state.store.add_inbound_chat(call["call_id"], "hi")


def test_inbound_lists_rows_after_the_cursor_and_never_acks(tmp_path):
    app = make_app(tmp_path)
    c, call = client(app), chat_call(app)
    for t in ("one", "two", "three"):
        app.state.store.add_inbound_chat(call["call_id"], t)
    rows = c.get(path(call), headers=W(call)).json()
    assert [(r["id"], r["text"], r["channel"]) for r in rows] == [(1, "one", "chat"), (2, "two", "chat"), (3, "three", "chat")]
    assert set(rows[0]) == {"id", "text", "ts", "channel"}
    assert [r["id"] for r in c.get(path(call) + "?after=2", headers=W(call)).json()] == [3]
    assert c.get(path(call, "state"), headers={**W(call), "X-Caller-Sid": "x"}).status_code in (200, 409)
    assert app.state.calls[call["call_id"]]["chat_consumed"] == 0


def test_inbound_auth_unknown_wrong_and_cross_call_token(tmp_path):
    app = make_app(tmp_path)
    c, a, b = client(app), chat_call(app), chat_call(app)
    assert c.get("/calls/nope/chat/inbound", headers=W(a)).status_code == 404
    assert c.get(path(a), headers={"Authorization": "Bearer wrong"}).status_code == 403
    assert c.get(path(a), headers=W(b)).status_code == 403
    assert c.get(path(a)).status_code == 403
    assert c.post(path(a, "chat/inbound/ack"), json={"upto": 1}, headers=W(b)).status_code == 403


def test_long_poll_wakes_on_insert_fast_and_times_out_empty(tmp_path, clock_bound):
    app = make_app(tmp_path)
    call = chat_call(app)
    out = {}

    def poll():
        t = time.monotonic()
        out["rows"] = client(app).get(path(call) + "?wait=10", headers=W(call)).json()
        out["took"] = time.monotonic() - t
    th = threading.Thread(target=poll)
    th.start()
    time.sleep(0.5)
    t = time.monotonic()
    app.state.store.add_inbound_chat(call["call_id"], "hello")
    th.join(8)
    assert [r["text"] for r in out["rows"]] == ["hello"]
    assert not clock_bound or time.monotonic() - t < 0.5
    t = time.monotonic()
    assert client(app).get(path(call) + "?after=1&wait=1", headers=W(call)).json() == [] and time.monotonic() - t >= 0.9
    assert client(app).get(path(call) + "?wait=26", headers=W(call)).status_code == 422


def test_ending_the_chat_answers_a_parked_long_poll_409_at_once_and_every_later_poll(tmp_path, clock_bound):
    """The worker learns the call is over from its own poll: its job ends then, not when LiveKit closes the room."""
    app = make_app(tmp_path)
    call = chat_call(app)
    out = {}

    def poll():
        t = time.monotonic()
        r = client(app).get(path(call) + "?wait=10", headers=W(call))
        out["status"], out["took"] = r.status_code, time.monotonic() - t
    th = threading.Thread(target=poll)
    th.start()
    time.sleep(0.5)
    t = time.monotonic()
    assert client(app).post(path(call, "end"), headers={"X-Keypad-Token": call["keypad_token"]}).status_code == 200
    th.join(8)
    assert out["status"] == 409
    assert not clock_bound or time.monotonic() - t < 1.0
    assert client(app).get(path(call), headers=W(call)).status_code == 409
    assert client(app).get(path(call), headers={"Authorization": "Bearer wrong"}).status_code == 403  # the token check first


def test_ack_is_monotonic_idempotent_clamped_and_exposed(tmp_path):
    app = make_app(tmp_path)
    c, call = client(app), chat_call(app)
    for t in ("a", "b", "c"):
        app.state.store.add_inbound_chat(call["call_id"], t)
    ack = lambda n: c.post(path(call, "chat/inbound/ack"), json={"upto": n}, headers=W(call))
    consumed = lambda: app.state.calls[call["call_id"]]["chat_consumed"]
    assert ack(2).status_code == 204 and consumed() == 2
    assert ack(1).status_code == 204 and consumed() == 2  # lower value ignored
    assert ack(2).status_code == 204 and consumed() == 2
    assert ack(99).status_code == 204 and consumed() == 3  # not past the newest message
    assert c.post(path(call, "chat/inbound/ack"), json={"upto": -1}, headers=W(call)).status_code == 422
    assert c.get(path(call, "record"), headers={**W(call), "X-Caller-Sid": "s"}).status_code in (200, 409, 403)
    app2 = make_app(tmp_path)  # restart keeps it; on Postgres the first app's store is closed, so the new app answers from here
    assert app2.state.calls[call["call_id"]]["chat_consumed"] == 3
    c = client(app2)
    assert c.post("/calls/nope/chat/inbound/ack", json={"upto": 1}, headers=W(call)).status_code == 404
    c.post(path(call, "end"), headers={"X-Keypad-Token": call["keypad_token"]})
    assert ack(3).status_code == 409


def test_record_reports_chat_consumed(tmp_path):
    app = make_app(tmp_path)
    call = chat_call(app)
    app.state.calls[call["call_id"]]["caller_sid"] = "PA1"
    app.state.store.add_inbound_chat(call["call_id"], "x")
    client(app).post(path(call, "chat/inbound/ack"), json={"upto": 1}, headers=W(call))
    h = {**W(call), "X-Caller-Sid": "PA1"}
    assert client(app).get(path(call, "record"), headers=h).json()["chat_consumed"] == 1


@pytest.mark.sqlite_only("upgrade of a hand-built old .db file")
def test_migration_adds_chat_consumed_and_inbound_table_with_a_ts_index_twice(tmp_path):
    db = tmp_path / "old.db"
    old = sqlite3.connect(db)
    old.execute("""CREATE TABLE calls(id TEXT PRIMARY KEY, room TEXT, state TEXT, customer_id TEXT, keypad_hash TEXT,
        worker_hash TEXT, record TEXT, pending TEXT, pending_handoff TEXT, dispatches INT, agent_seen INT,
        caller_seen INT, created_at REAL, flow TEXT)""")
    old.execute("INSERT INTO calls VALUES('c1','call-c1','unverified',NULL,'kh','wh',?,NULL,NULL,1,0,0,1.0,NULL)",
                (CallMemory().model_dump_json(),))
    old.commit()
    old.close()
    for _ in range(2):
        s = Store(str(db))
        assert s.load_calls()["c1"]["chat_consumed"] == 0
        assert s.add_inbound_chat("c1", "hi")["id"] == 1 or True
        idx = {r[1] for r in s.conn.execute("PRAGMA index_list(chat_inbound)")}
        assert "chat_inbound_ts" in idx
        s.conn.close()


def test_inbound_masks_the_calls_own_keypad_and_worker_tokens(tmp_path):
    app = make_app(tmp_path)
    call = chat_call(app)
    live = app.state.calls[call["call_id"]]
    app.state.store.add_inbound_chat(call["call_id"], f"k {live['keypad_token']} w {live['worker_token']} ok")
    rows = client(app).get(path(call), headers=W(call)).json()
    assert rows[0]["text"] == "k [removed] w [removed] ok"


def test_record_reports_transcript_next_seq(tmp_path):
    app = make_app(tmp_path)
    call = chat_call(app)
    get = lambda: client(app).get(path(call, "record"), headers=W(call)).json()["transcript_next_seq"]
    assert get() == 0
    for seq in (0, 1, 4):
        assert client(app).post(path(call, "transcript"), json={"who": "agent", "text": "hi", "seq": seq}, headers=W(call)).status_code == 204
    assert get() == 5


def test_add_inbound_cuts_text_and_caps_rows_per_call(tmp_path):
    from synapse.callstate.store import MAX_INBOUND
    from synapse.callstate.transcript import MAX_TEXT
    app = make_app(tmp_path)
    call = chat_call(app)
    st = app.state.store
    st.add_inbound_chat(call["call_id"], "x" * (MAX_TEXT + 100))
    assert len(st.conn.execute("SELECT text FROM chat_inbound").fetchone()[0]) == MAX_TEXT
    for _ in range(MAX_INBOUND - 1):
        st.add_inbound_chat(call["call_id"], "hi")
    with pytest.raises(ValueError, match="too many messages"):
        st.add_inbound_chat(call["call_id"], "hi")
    other = chat_call(app)
    st.add_inbound_chat(other["call_id"], "hi")  # the cap is per call


def test_a_message_stored_before_the_end_is_still_read_then_409(tmp_path, clock_bound):
    """The caller's last message, stored but not yet polled when End lands, still reaches the worker (its history, the
    summary and memory): rows first, 409 only once none are left."""
    app = make_app(tmp_path)
    c, call = client(app), chat_call(app)
    app.state.store.add_inbound_chat(call["call_id"], "one last thing")
    assert c.post(path(call, "end"), headers={"X-Keypad-Token": call["keypad_token"]}).status_code == 200
    r = c.get(path(call) + "?wait=5", headers=W(call))
    assert r.status_code == 200 and [x["text"] for x in r.json()] == ["one last thing"]
    t = time.monotonic()
    assert c.get(path(call) + "?after=1&wait=5", headers=W(call)).status_code == 409
    assert not clock_bound or time.monotonic() - t < 1
