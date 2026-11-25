"""chat-verify call-state part: while the worker has asked for a secret (chat/expect), POST /messages takes the caller's
next message as that secret: the stored row is a fixed placeholder, the raw text is held in memory for the worker only."""
import pytest
from fastapi.testclient import TestClient

from synapse.callstate.app import create_app

ORIGIN = "http://127.0.0.1:8800"
DOB, CODE, CID = "14 March 1988", "482913", "C1001"
HOLD = {"id": "[customer ID withheld]", "dob": "[date of birth withheld]", "code": "[code withheld]"}


class Clock:
    t = 1000.0

    def __call__(self):
        return self.t


def build(tmp_path, monkeypatch, flag=True):
    if flag:
        monkeypatch.setenv("SYNAPSE_CHAT_VERIFY", "1")
        monkeypatch.setenv("OTP_SENDER", "demo_phone")
    else:
        monkeypatch.delenv("SYNAPSE_CHAT_VERIFY", raising=False)
    clk = Clock()
    app = create_app(dispatcher=type("D", (), {"dispatch": lambda *a: None})(), audit_path=str(tmp_path / "audit.jsonl"),
                     clock=clk, state_db=str(tmp_path / "state.db"))
    c = TestClient(app, base_url=ORIGIN, headers={"Origin": ORIGIN})
    call = c.post("/calls", json={"channel": "chat"}).json()
    call["worker"] = {"Authorization": "Bearer " + app.state.calls[call["call_id"]]["worker_token"]}
    return c, clk, call


@pytest.fixture
def env(tmp_path, monkeypatch):
    return build(tmp_path, monkeypatch)


def expect(c, call, kind):
    return c.post(f"/calls/{call['call_id']}/chat/expect", json={"kind": kind}, headers=call["worker"])


def say(c, call, text):
    return c.post(f"/calls/{call['call_id']}/messages", json={"text": text}, headers={"X-Keypad-Token": call["keypad_token"]})


def inbound(c, call):
    return c.get(f"/calls/{call['call_id']}/chat/inbound?wait=0.1", headers=call["worker"]).json()


def ack(c, call, upto):
    return c.post(f"/calls/{call['call_id']}/chat/inbound/ack", json={"upto": upto}, headers=call["worker"])


def everywhere(c, call, tmp_path):
    """Every place the call-state keeps text: stored rows, the call dict, the audit file."""
    rows = c.app.state.store.inbound_after(call["call_id"], 0, limit=1000)
    return repr(rows) + repr(c.app.state.calls[call["call_id"]]) + (tmp_path / "audit.jsonl").read_text()


@pytest.mark.parametrize("kind,text", [("dob", DOB), ("id", CID), ("code", CODE)])
def test_expected_secret_is_stored_as_placeholder_and_read_raw_once_by_the_worker(env, tmp_path, kind, text):
    c, clk, call = env
    assert expect(c, call, kind).status_code == 200
    assert say(c, call, text).json() == {"state": "sent"}
    assert text not in everywhere(c, call, tmp_path)
    rows = inbound(c, call)
    assert [(r["text"], r["secret"], r["raw"]) for r in rows] == [(HOLD[kind], kind, text)]
    assert ack(c, call, rows[0]["id"]).status_code == 204
    after = inbound(c, call)
    assert [r["text"] for r in after] == [HOLD[kind]] and "raw" not in after[0] and "secret" not in after[0]


def test_one_message_per_ask_then_the_old_guard_is_back(env):
    c, clk, call = env
    expect(c, call, "dob")
    assert say(c, call, DOB).status_code == 200
    assert say(c, call, "my pin is 4821").status_code == 422
    assert [r["text"] for r in inbound(c, call)] == [HOLD["dob"]]


def test_without_expect_a_number_is_refused_as_before(env):
    c, clk, call = env
    assert say(c, call, DOB).status_code == 422
    assert inbound(c, call) == []


def test_flag_off_route_is_absent_and_numbers_are_refused(tmp_path, monkeypatch):
    c, clk, call = build(tmp_path, monkeypatch, flag=False)
    assert expect(c, call, "dob").status_code in (404, 405)
    assert say(c, call, DOB).status_code == 422


def test_none_clears_the_ask(env):
    c, clk, call = env
    expect(c, call, "code")
    assert expect(c, call, "none").status_code == 200
    assert say(c, call, CODE).status_code == 422


def test_the_ask_expires(env):
    c, clk, call = env
    expect(c, call, "code")
    clk.t += 361
    assert say(c, call, CODE).status_code == 422


def test_raw_is_dropped_on_expiry_and_on_call_end(env):
    c, clk, call = env
    expect(c, call, "dob")
    say(c, call, DOB)
    clk.t += 361
    assert "raw" not in inbound(c, call)[0]  # the placeholder row stays; the raw is gone
    expect(c, call, "code")
    say(c, call, CODE)
    assert inbound(c, call)[-1]["raw"] == CODE
    assert c.post(f"/calls/{call['call_id']}/closed", headers=call["worker"]).status_code == 200
    assert not c.app.state.chat_raw


def test_limits_still_apply_while_expecting(env):
    c, clk, call = env
    expect(c, call, "dob")
    assert say(c, call, "x" * 5000).status_code == 413
    assert inbound(c, call) == []


def test_expect_is_for_the_worker_only(env):
    c, clk, call = env
    assert c.post(f"/calls/{call['call_id']}/chat/expect", json={"kind": "dob"}, headers={"X-Keypad-Token": call["keypad_token"]}).status_code in (401, 403)
    assert c.post(f"/calls/{call['call_id']}/chat/expect", json={"kind": "dob"}).status_code in (401, 403)
    assert c.post(f"/calls/{call['call_id']}/chat/expect", json={"kind": "pin"}, headers=call["worker"]).status_code == 422


def test_ack_and_the_sweep_share_the_raw_dict_without_a_size_change_error(env):
    """The message route sweeps and fills chat_raw under raw_lock; ack deletes from it: both go through the same lock."""
    import threading
    import time
    c, clk, call = env
    app, cid, errors, stop = c.app, call["call_id"], [], threading.Event()

    def sweeper():  # what message() does under the lock
        i = 0
        while not stop.is_set():
            with app.state.ctx.raw_lock:
                for k in [k for k, v in app.state.chat_raw.items() if v[2] <= 0]:
                    del app.state.chat_raw[k]
                for n in range(50):
                    app.state.chat_raw[(cid, i := i + 1)] = ("id", "x", 9e9)
            time.sleep(0.001)  # the lock is not fair: let ack in
    t = threading.Thread(target=sweeper)
    t.start()
    try:
        for n in range(1, 40):
            r = ack(c, call, n * 10)
            if r.status_code != 204:
                errors.append(r.text)
    finally:
        stop.set()
        t.join()
    assert errors == []
