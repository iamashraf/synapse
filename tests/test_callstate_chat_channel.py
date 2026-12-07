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


@pytest.mark.sqlite_only("upgrade of a hand-built old .db file")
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


@pytest.mark.sqlite_only("upgrade of a hand-built old .db file")
def test_keypad_misses_column_is_added_once_and_defaults_to_zero(tmp_path):
    db = tmp_path / "state.db"
    old = sqlite3.connect(db)
    old.execute("""CREATE TABLE calls(id TEXT PRIMARY KEY, room TEXT, state TEXT, customer_id TEXT, keypad_hash TEXT,
        worker_hash TEXT, record TEXT, pending TEXT, pending_handoff TEXT, dispatches INT, agent_seen INT,
        caller_seen INT, created_at REAL, flow TEXT)""")
    old.execute("INSERT INTO calls VALUES('aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa','call-c1','unverified',NULL,'kh','wh',?,NULL,NULL,1,0,0,1.0,NULL)",
                (CallMemory().model_dump_json(),))
    old.commit()
    old.close()
    for _ in range(2):
        s = Store(str(db))
        assert [r[1] for r in s.conn.execute("PRAGMA table_info(calls)")].count("keypad_misses") == 1
        assert s.load_calls()["aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"]["keypad_misses"] == 0
        s.conn.close()


@pytest.mark.sqlite_only("upgrade of a hand-built old .db file")
def test_last_message_at_column_is_added_once_and_a_null_chat_survives_a_restart(tmp_path):
    db = tmp_path / "state.db"
    old = sqlite3.connect(db)
    old.execute("""CREATE TABLE calls(id TEXT PRIMARY KEY, room TEXT, state TEXT, customer_id TEXT, keypad_hash TEXT,
        worker_hash TEXT, record TEXT, pending TEXT, pending_handoff TEXT, dispatches INT, agent_seen INT,
        caller_seen INT, created_at REAL, flow TEXT)""")
    old.execute("INSERT INTO calls VALUES('aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa','call-c1','unverified',NULL,'kh','wh',?,NULL,NULL,1,0,0,1.0,NULL)",
                (CallMemory().model_dump_json(),))
    old.commit()
    old.close()
    for _ in range(2):  # the second open changes nothing
        s = Store(str(db))
        assert [r[1] for r in s.conn.execute("PRAGMA table_info(calls)")].count("last_message_at") == 1
        assert s.conn.execute("SELECT last_message_at FROM calls").fetchall() == [(None,)]
        assert s.load_calls()["aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"]["last_message_at"] is None
        s.conn.close()
    app = make_app(tmp_path)  # a restored chat with no stamp is not idled out at once
    call = app.state.calls["aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"]
    call["channel"] = "chat"
    client(app).post("/calls")  # any request reaps
    assert call["state"] != "ended"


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


class LK(Recorder):
    def __init__(self, fail=False):
        super().__init__()
        self.meta, self.fail = [], fail

    def set_room_metadata(self, room, metadata):
        if self.fail:
            raise RuntimeError("livekit down")
        self.meta.append((room, json.loads(metadata)))


def leg(app, call, token=None):
    return client(app).post(f"/calls/{call['call_id']}/voice-leg", headers={"X-Keypad-Token": call["keypad_token"] if token is None else token})


def test_voice_leg_switches_a_chat_call_sets_room_metadata_and_issues_a_token(tmp_path):
    lk = LK()
    app = make_app(tmp_path, dispatcher=lk)
    call = client(app).post("/calls", json={"channel": "chat"}).json()
    r = leg(app, call)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["call_id"] == call["call_id"] and body["room"] == call["room"] and body["token"] and "keypad_token" not in body
    assert lk.meta == [(call["room"], {"channel": "chat+voice"})]
    assert app.state.calls[call["call_id"]]["channel"] == "chat+voice"
    assert leg(app, call).status_code == 200  # a retry (reconnect) gets a fresh token
    assert make_app(tmp_path).state.calls[call["call_id"]]["channel"] == "chat+voice"  # durable (a restart closes the first app's store on Postgres)


def test_voice_leg_refuses_voice_calls_bad_tokens_ended_calls_and_livekit_failure(tmp_path):
    lk = LK()
    app = make_app(tmp_path, dispatcher=lk)
    voice = client(app).post("/calls").json()
    chat = client(app).post("/calls", json={"channel": "chat"}).json()
    other = client(app).post("/calls", json={"channel": "chat"}).json()
    assert leg(app, voice).status_code == 409
    assert leg(app, chat, other["keypad_token"]).status_code == 403
    assert leg(app, chat, "").status_code == 403
    assert client(app).post("/calls/nope/voice-leg", headers={"X-Keypad-Token": "x"}).status_code == 404
    assert lk.meta == [] and app.state.calls[chat["call_id"]]["channel"] == "chat"
    lk.fail = True
    assert leg(app, chat).status_code == 502 and app.state.calls[chat["call_id"]]["channel"] == "chat"
    lk.fail = False
    client(app).post(f"/calls/{chat['call_id']}/end", headers={"X-Keypad-Token": chat["keypad_token"]})
    assert leg(app, chat).status_code == 409


def test_voice_leg_on_a_chat_voice_call_is_idempotent_with_no_second_livekit_call(tmp_path):
    lk = LK()
    app = make_app(tmp_path, dispatcher=lk)
    call = client(app).post("/calls", json={"channel": "chat"}).json()
    a, b = leg(app, call), leg(app, call)
    assert a.status_code == b.status_code == 200
    assert a.json()["room"] == b.json()["room"] and b.json()["token"]  # per-request token; same-second JWTs are byte-equal
    assert len(lk.meta) == 1


def test_voice_leg_is_rate_limited_like_call_creation(tmp_path, monkeypatch):
    monkeypatch.setenv("CALL_RATE_LIMIT", "3")
    app = make_app(tmp_path, dispatcher=LK())
    call = client(app).post("/calls", json={"channel": "chat"}).json()  # takes one of the 3 slots
    assert [leg(app, call).status_code for _ in range(3)] == [200, 200, 429]
    assert leg(app, call).headers["Retry-After"]


def test_worker_routes_skip_the_caller_joined_check_only_on_chat_calls(tmp_path):
    app = make_app(tmp_path)
    c = client(app)
    chat, voice = (c.post("/calls", **kw).json() for kw in ({"json": {"channel": "chat"}}, {}))
    for call, want in ((chat, (200, 204)), (voice, (409, 409))):
        h = {"Authorization": f"Bearer {app.state.calls[call['call_id']]['worker_token']}"}
        rec = c.get(f"/calls/{call['call_id']}/record", headers=h)
        line = c.post(f"/calls/{call['call_id']}/transcript", json={"who": "agent", "text": "hi", "seq": 0}, headers=h)
        assert (rec.status_code, line.status_code) == want


def test_chat_create_mints_no_room_token_voice_create_still_does_and_voice_leg_does(tmp_path):
    app = make_app(tmp_path, dispatcher=LK())
    chat = client(app).post("/calls", json={"channel": "chat"}).json()
    assert set(chat) == {"call_id", "room", "keypad_token"}
    assert set(client(app).post("/calls").json()) >= {"token", "livekit", "keypad_token"}
    assert leg(app, chat).json()["token"]
