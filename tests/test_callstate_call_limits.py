import json

import pytest
from fastapi.testclient import TestClient

from synapse.callstate.app import create_app
from synapse.callstate.limits import InMemoryCallLimiter

ORIGIN = "http://127.0.0.1:8800"


class Dispatcher:
    def dispatch(self, agent_name, room, metadata):
        pass


class Clock:
    t = 1000.0

    def __call__(self):
        return self.t


@pytest.fixture
def env(tmp_path):
    clk = Clock()
    app = create_app(dispatcher=Dispatcher(), audit_path=str(tmp_path / "audit.jsonl"), clock=clk)
    c = TestClient(app, base_url=ORIGIN, headers={"Origin": ORIGIN})
    return c, clk, tmp_path / "audit.jsonl"


def _new(c, joined=False):
    call = c.post("/calls").json()
    call["worker_token"] = c.app.state.calls[call["call_id"]]["worker_token"]
    if joined:
        r = c.post(f"/calls/{call['call_id']}/caller_joined", json={"sid": "PA_first"}, headers=_w(call))
        assert r.status_code == 200
    return call


def _w(call):
    return {"Authorization": f"Bearer {call['worker_token']}", "X-Caller-Sid": "PA_first"}


def _state(c, call):
    return c.get(f"/calls/{call['call_id']}/state", headers=_w(call)).json()["state"]


def _expired_rows(audit, call):
    rows = [json.loads(x) for x in audit.read_text().splitlines()]
    return [r for r in rows if r["call_id"] == call["call_id"] and r["action"] == "expired"]


def test_unjoined_call_past_the_token_life_is_ended_expired(env):
    c, clk, audit = env
    call = _new(c)
    clk.t += 601  # CALL_TOKEN_TTL default 600
    c.post("/calls")  # any create reaps
    assert c.app.state.calls[call["call_id"]]["state"] == "ended"  # never joined, so no sid to read it with
    assert len(_expired_rows(audit, call)) == 1


def test_joined_call_past_the_30_minute_limit_is_ended_expired(env):
    c, clk, audit = env
    call = _new(c, joined=True)
    clk.t += 1801  # CALL_MAX_SECONDS default 1800
    c.post("/calls")  # any create reaps
    assert _state(c, call) == "ended"
    assert len(_expired_rows(audit, call)) == 1
    c.post("/calls")  # a second reap adds no second row
    assert len(_expired_rows(audit, call)) == 1


def test_joined_call_is_lapsed_once_at_max_seconds_and_its_slot_is_freed():
    lim = InMemoryCallLimiter(10, 60.0, 100, 1800.0, 100, 100, token_ttl=600.0)
    lim.admit("a", 0.0, "joined")
    lim.mark_joined("joined")
    assert lim.take_lapsed(1799.0) == [] and "joined" in lim._live
    assert lim.take_lapsed(1800.0) == ["joined"] and "joined" not in lim._live
    assert lim.take_lapsed(1801.0) == []


@pytest.fixture
def chat_env(tmp_path, monkeypatch):
    monkeypatch.setenv("CALL_TOKEN_TTL", "60")
    monkeypatch.setenv("CALL_MAX_SECONDS", "300")
    clk = Clock()
    mk = lambda: TestClient(create_app(dispatcher=Dispatcher(), audit_path=str(tmp_path / "audit.jsonl"), clock=clk,  # noqa: E731
                                       state_db=str(tmp_path / "state.db")), base_url=ORIGIN, headers={"Origin": ORIGIN})
    return mk, clk, tmp_path / "audit.jsonl"


def _chat(c):
    return c.post("/calls", json={"channel": "chat"}).json()


def _say(c, call, text="hello"):
    return c.post(f"/calls/{call['call_id']}/messages", json={"text": text}, headers={"X-Keypad-Token": call["keypad_token"]})


def _ended(c, call):
    return c.app.state.calls[call["call_id"]]["state"] == "ended"


def test_chat_with_a_message_outlives_the_token_ttl(chat_env):
    mk, clk, _ = chat_env
    c = mk()
    call = _chat(c)
    assert _say(c, call).status_code == 200
    clk.t += 61
    c.post("/calls")  # any request reaps
    assert not _ended(c, call)


def test_chat_with_a_message_ends_at_call_max_seconds(chat_env):
    mk, clk, audit = chat_env
    c = mk()
    call = _chat(c)
    _say(c, call)
    clk.t += 301
    c.post("/calls")
    assert _ended(c, call) and len(_expired_rows(audit, call)) == 1


def test_spamming_cannot_keep_a_chat_alive_past_call_max_seconds(chat_env):
    mk, clk, _ = chat_env
    c = mk()
    call = _chat(c)
    codes = []
    for _ in range(12):  # a message every 29 s, well inside the chat's own idle limit
        codes.append(_say(c, call).status_code)
        clk.t += 29
    assert codes[:11] == [200] * 11 and codes[11] == 409 and _ended(c, call)  # the 300 s limit counts from the first message


def test_chat_with_no_message_still_lapses_at_the_token_ttl(chat_env):
    mk, clk, _ = chat_env
    c = mk()
    call = _chat(c)
    clk.t += 61
    c.post("/calls")
    assert _ended(c, call)


def test_refused_first_message_does_not_mark_joined(chat_env):
    mk, clk, _ = chat_env
    c = mk()
    call = _chat(c)
    assert _say(c, call, "4111 1111 1111 1111").status_code != 200
    assert _say(c, call, "x" * 501).status_code != 200
    assert c.post(f"/calls/{call['call_id']}/messages", json={"text": "hi"}, headers={"X-Keypad-Token": "wrong"}).status_code != 200
    assert not c.app.state.calls[call["call_id"]]["caller_joined"]
    clk.t += 61
    c.post("/calls")
    assert _ended(c, call)


def test_chat_joined_survives_a_restart(chat_env):
    mk, clk, _ = chat_env
    c = mk()
    call = _chat(c)
    _say(c, call)
    c2 = mk()  # a second app over the same state file
    assert c2.app.state.calls[call["call_id"]]["caller_joined"]
    clk.t += 61
    c2.post("/calls")
    assert not _ended(c2, call)


def test_one_caller_joined_row_per_chat(chat_env):
    mk, _, audit = chat_env
    c = mk()
    call = _chat(c)
    for _ in range(3):
        _say(c, call)
    rows = [json.loads(x) for x in audit.read_text().splitlines()]
    assert len([r for r in rows if r["call_id"] == call["call_id"] and r["action"] == "caller_joined"]) == 1


def test_chat_plus_voice_first_message_marks_joined(chat_env):
    mk, clk, _ = chat_env
    c = mk()
    call = _chat(c)
    c.app.state.calls[call["call_id"]]["channel"] = "chat+voice"  # the voice leg's route does this; the join rule must not depend on a pure chat
    assert _say(c, call).status_code == 200
    assert c.app.state.calls[call["call_id"]]["caller_joined"]


def test_a_failing_store_write_leaves_the_chat_unjoined(chat_env, monkeypatch):
    mk, clk, _ = chat_env
    c = mk()
    call = _chat(c)
    monkeypatch.setattr(c.app.state.store, "add_inbound_chat", lambda *a, **k: (_ for _ in ()).throw(ValueError("too many messages")))
    assert _say(c, call).status_code == 429
    assert not c.app.state.calls[call["call_id"]]["caller_joined"]
    clk.t += 61
    c.post("/calls")
    assert _ended(c, call)  # still the admission rule: nothing was accepted


@pytest.fixture
def idle_env(tmp_path, monkeypatch):
    monkeypatch.setenv("CALL_MAX_SECONDS", "1800")
    clk = Clock()
    mk = lambda: TestClient(create_app(dispatcher=Dispatcher(), audit_path=str(tmp_path / "audit.jsonl"), clock=clk,  # noqa: E731
                                       state_db=str(tmp_path / "state.db")), base_url=ORIGIN, headers={"Origin": ORIGIN})
    return mk, clk, tmp_path / "audit.jsonl"


def test_idle_chat_is_reaped_at_600_s(idle_env):
    mk, clk, audit = idle_env
    c = mk()
    call = _chat(c)
    _say(c, call)
    clk.t += 599
    c.post("/calls")
    assert not _ended(c, call)
    clk.t += 2
    c.post("/calls")  # the reaper, not a message, ends it
    assert _ended(c, call) and len(_expired_rows(audit, call)) == 0
    assert c.app.state.calls[call["call_id"]]["ended_reason"] == "expired"


def test_a_message_at_599_s_keeps_the_chat(idle_env):
    mk, clk, _ = idle_env
    c = mk()
    call = _chat(c)
    _say(c, call)
    clk.t += 599
    assert _say(c, call).status_code == 200
    clk.t += 599
    c.post("/calls")
    assert not _ended(c, call)


def test_spam_every_500_s_ends_at_call_max_seconds(idle_env):
    mk, clk, _ = idle_env
    c = mk()
    call = _chat(c)
    codes = []
    for _ in range(5):
        codes.append(_say(c, call).status_code)
        clk.t += 500
    assert codes[:4] == [200] * 4 and codes[4] == 409 and _ended(c, call)  # the 5th is at 2000 s


def test_idle_clock_survives_a_restart(idle_env):
    mk, clk, _ = idle_env
    c = mk()
    call = _chat(c)
    _say(c, call)
    c2 = mk()
    assert c2.app.state.calls[call["call_id"]]["last_message_at"]
    clk.t += 601
    c2.post("/calls")
    assert _ended(c2, call)


def test_idle_end_writes_one_idle_row_without_the_message_text(idle_env):
    mk, clk, audit = idle_env
    c = mk()
    call = _chat(c)
    _say(c, call, "zebrapin hello")
    clk.t += 601
    c.post("/calls")
    c.post("/calls")  # a second reap adds nothing
    rows = [json.loads(x) for x in audit.read_text().splitlines()]
    idle = [r for r in rows if r["call_id"] == call["call_id"] and r["action"] == "idle"]
    assert len(idle) == 1 and idle[0]["outcome"] == "allowed"
    assert c.app.state.calls[call["call_id"]]["ended_reason"] == "expired"
    assert "zebrapin" not in audit.read_text()
