import json
import sqlite3

import pytest

from synapse.callmemory import CallMemory
from synapse.callstate.staff import channel_of
from synapse.callstate.store import Store
from test_callstate_store import ORIGIN, client, make_app


class Recorder:
    def __init__(self):
        self.sent = []

    def dispatch(self, agent_name, room, metadata):
        self.sent.append(json.loads(metadata))


def test_old_schema_file_migrates_twice_and_old_rows_read_voice(tmp_path):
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
        assert [r[1] for r in s.conn.execute("PRAGMA table_info(calls)")].count("channel") == 1
        assert s.load_calls()["c1"]["channel"] == "voice"
        s.conn.close()


def test_create_stores_channel_dispatches_it_and_stamps_events(tmp_path):
    rec = Recorder()
    app = make_app(tmp_path, dispatcher=rec)
    c = client(app)
    chat = c.post("/calls", json={"channel": "chat"}).json()
    voice = c.post("/calls").json()
    assert app.state.calls[chat["call_id"]]["channel"] == "chat" and app.state.calls[voice["call_id"]]["channel"] == "voice"
    assert [m["channel"] for m in rec.sent] == ["chat", "voice"]
    started = {e["call_id"]: e["data"]["channel"] for e in app.state.store.events_after(0)[0] if e["kind"] == "call.started"}
    assert started == {chat["call_id"]: "chat", voice["call_id"]: "voice"}
    app2 = make_app(tmp_path)  # restart: the row keeps it
    assert app2.state.calls[chat["call_id"]]["channel"] == "chat"


def test_unknown_channel_is_refused(tmp_path):
    assert client(make_app(tmp_path)).post("/calls", json={"channel": "sms"}).status_code == 422


@pytest.mark.parametrize("value,want", [("voice", "voice"), ("chat", "chat"), ("chat+voice", "chat+voice"),
                                        (None, "voice"), ("junk", "voice")])
def test_staff_channel_is_a_closed_set(value, want):
    assert channel_of({"channel": value}) == want


def test_every_event_of_a_call_carries_its_channel(tmp_path):
    app = make_app(tmp_path)
    c = client(app)
    call = c.post("/calls", json={"channel": "chat"}).json()
    cid = call["call_id"]
    c.post(f"/calls/{cid}/end", headers={"X-Keypad-Token": call["keypad_token"]})
    rows = [e for e in app.state.store.events_after(0)[0] if e["call_id"] == cid]
    assert {e["kind"] for e in rows} >= {"call.started", "call.ended"}
    assert all(e["data"]["channel"] == "chat" for e in rows)
