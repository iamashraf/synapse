import json

import pytest
from fastapi.testclient import TestClient

import synapse.callstate.app as cs_app
from synapse.callstate.app import create_app

ORIGIN = "http://127.0.0.1:8800"
CARD = "4111111111111111"


class Dispatcher:
    def dispatch(self, agent_name, room, metadata):
        pass


class Clock:
    t = 1000.0

    def __call__(self):
        return self.t


@pytest.fixture
def env(tmp_path, monkeypatch):
    sent = []
    monkeypatch.setattr(cs_app, "deliver_to_worker", lambda call_id, text: sent.append((call_id, text)))
    clk = Clock()
    # a joined call is otherwise ended at CALL_MAX_SECONDS (1800): long enough here to reach the chat's own 2 h cap
    monkeypatch.setenv("CALL_MAX_SECONDS", "100000")
    app = create_app(dispatcher=Dispatcher(), audit_path=str(tmp_path / "audit.jsonl"), clock=clk,
                     state_db=str(tmp_path / "state.db"))
    c = TestClient(app, base_url=ORIGIN, headers={"Origin": ORIGIN})
    call = c.post("/calls").json()
    worker = c.app.state.calls[call["call_id"]]["worker_token"]  # joined, so the room token's life does not end the call
    assert c.post(f"/calls/{call['call_id']}/caller_joined", headers={"Authorization": f"Bearer {worker}"}).status_code == 200
    return c, clk, call, sent, tmp_path


def say(c, call, text, token=None):
    return c.post(f"/calls/{call['call_id']}/messages", json={"text": text},
                  headers={"X-Keypad-Token": call["keypad_token"] if token is None else token})


def stored(c, call):
    return c.app.state.calls[call["call_id"]].get("inbound_chat", [])


def test_happy_path_stores_a_chat_turn_and_delivers_it(env):
    c, clk, call, sent, _ = env
    r = say(c, call, "press 1 please")
    assert r.status_code == 200
    assert stored(c, call) == [{"id": 0, "at": stored(c, call)[0]["at"], "text": "press 1 please", "channel": "chat"}]
    assert not c.app.state.calls[call["call_id"]].get("transcript")  # the worker owns transcript seq
    assert sent == [(call["call_id"], "press 1 please")]
    clk.t += 3
    say(c, call, "and again")
    assert [l["id"] for l in stored(c, call)] == [0, 1]


def test_wrong_token_refused(env):
    c, _, call, sent, _ = env
    assert say(c, call, "hi", token="nope").status_code == 403
    assert stored(c, call) == [] and sent == []


@pytest.mark.parametrize("text", ["my pin is 4821", "pin: four eight two one", f"card {CARD}", "4 8 2 1",
                                  f"{CARD[:4]} {CARD[4:8]} {CARD[8:12]} {CARD[12:]}"])
def test_pin_or_card_refused_before_storage_and_relay(env, text):
    c, _, call, sent, tmp = env
    r = say(c, call, text)
    assert r.status_code == 422
    assert r.json()["detail"] == cs_app.CHAT_LINES["pin_or_card"]
    assert stored(c, call) == [] and sent == []
    audit = (tmp / "audit.jsonl").read_text()
    for bad in ("4821", CARD, "four eight two one"):
        assert bad not in audit and bad not in r.text
    assert '"reason": "pin_or_card"' in audit


def test_rate_limit_five_in_ten_seconds(env):
    c, clk, call, sent, _ = env
    for _ in range(5):
        assert say(c, call, "hello").status_code == 200
    r = say(c, call, "hello")
    assert r.status_code == 429 and r.json()["detail"] == cs_app.CHAT_LINES["rate"]
    assert len(stored(c, call)) == 5 and len(sent) == 5
    clk.t += 10
    assert say(c, call, "hello").status_code == 200


def test_message_over_500_chars_refused(env):
    c, _, call, sent, _ = env
    r = say(c, call, "a" * 501)
    assert r.status_code == 413 and r.json()["detail"] == cs_app.CHAT_LINES["too_long"]
    assert stored(c, call) == [] and sent == []
    assert say(c, call, "a" * 500).status_code == 200


def test_200_messages_per_session(env):
    c, clk, call, sent, _ = env
    for _ in range(200):
        assert say(c, call, "hi").status_code == 200
        clk.t += 2
    r = say(c, call, "hi")
    assert r.status_code == 429 and r.json()["detail"] == cs_app.CHAT_LINES["session_cap"]
    assert len(sent) == 200


def test_idle_30_minutes_ends_the_chat(env):
    c, clk, call, sent, tmp = env
    say(c, call, "hi")
    clk.t += 1801
    r = say(c, call, "still there")
    assert r.status_code == 409 and r.json()["detail"] == cs_app.CHAT_LINES["ended"]
    assert len(sent) == 1 and len(stored(c, call)) == 1
    assert c.app.state.calls[call["call_id"]]["ended_reason"] == "expired"


def test_two_hour_maximum_ends_the_chat(env):
    c, clk, call, sent, _ = env
    say(c, call, "hi")
    for _ in range(4):  # never idle 30 min, but past 2 h in all
        clk.t += 1799
        assert say(c, call, "hi").status_code == 200
    clk.t += 1799
    r = say(c, call, "hi")
    assert r.status_code == 409 and r.json()["detail"] == cs_app.CHAT_LINES["ended"]
    assert len(sent) == 5


def test_keypad_token_pasted_in_chat_is_masked(env):
    c, _, call, sent, tmp = env
    assert say(c, call, f"my token {call['keypad_token']}").status_code == 200
    assert call["keypad_token"] not in json.dumps(stored(c, call)) and call["keypad_token"] not in sent[0][1]
