import base64
import json
import re
import secrets
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from synapse.callstate.app import create_app
from synapse.callstate.limits import InMemoryCallLimiter


class FakeDispatcher:
    def __init__(self):
        self.calls = []

    def dispatch(self, agent_name, room, metadata):
        self.calls.append((agent_name, room, metadata))


ORIGIN = "http://127.0.0.1:8800"  # where the call page is served; the browser sends this Origin and Host itself


def page(app, **kw):
    return TestClient(app, base_url=ORIGIN, headers={"Origin": ORIGIN}, **kw)


@pytest.fixture
def env(tmp_path):
    audit = tmp_path / "audit.jsonl"
    disp = FakeDispatcher()
    app = create_app(dispatcher=disp, audit_path=str(audit), handoff_timeout=0.05)
    return page(app), disp, audit


def new_call(c):
    return c.post("/calls").json()


def verify(c, call, pin="4821", cid="C1001", last4="1111", token=None):
    return c.post(
        f"/calls/{call['call_id']}/verify",
        json={"customer_id": cid, "pin": pin, "card_last4": last4},
        headers={"X-Keypad-Token": token or call["keypad_token"]},
    )


def worker(call):
    return {"Authorization": f"Bearer {call['worker_token']}"}


def test_create_call(env):
    c, _, _ = env
    call = new_call(c)
    assert call["room"] == f"call-{call['call_id']}"
    assert call["token"] and call["keypad_token"]


def test_worker_token_not_returned_to_browser(env):
    c, _, _ = env
    assert "worker_token" not in c.post("/calls").json()


# the browser never sees worker_token, so tests read it server-side
def mk(c):
    call = new_call(c)
    call["worker_token"] = c.app.state.calls[call["call_id"]]["worker_token"]
    return call


def test_verify_success_and_state(env):
    c, _, _ = env
    call = mk(c)
    assert verify(c, call).status_code == 200
    s = c.get(f"/calls/{call['call_id']}/state", headers=worker(call)).json()
    assert s == {"state": "verified", "customer_id": "C1001"}


def test_wrong_pin(env):
    c, _, _ = env
    call = mk(c)
    assert verify(c, call, pin="0000").status_code == 401
    s = c.get(f"/calls/{call['call_id']}/state", headers=worker(call)).json()
    assert s["state"] == "unverified"


def test_lockout_persists_across_calls(env):
    c, _, _ = env
    a, b = mk(c), mk(c)
    assert verify(c, a, pin="0000").status_code == 401
    assert verify(c, a, pin="0000").status_code == 401
    assert verify(c, b, pin="0000").status_code == 401
    # locked now, even with the right PIN, even on a fresh call
    assert verify(c, mk(c)).status_code == 403
    assert verify(c, a).status_code == 403


def test_wrong_keypad_token(env):
    c, _, _ = env
    call = mk(c)
    assert verify(c, call, token="nope").status_code == 403


def test_state_auth(env):
    c, _, _ = env
    call = mk(c)
    url = f"/calls/{call['call_id']}/state"
    assert c.get(url).status_code == 403
    assert c.get(url, headers={"Authorization": "Bearer bad"}).status_code == 403
    assert c.get(url, headers={"Authorization": f"Bearer {call['keypad_token']}"}).status_code == 403
    assert c.get(url, headers=worker(call)).status_code == 200


def act(c, call, name, card_id):
    return c.post(f"/calls/{call['call_id']}/action/{name}", json={"card_id": card_id}, headers=worker(call))


def confirm(c, call, card_id):
    assert act(c, call, "request_freeze", card_id).status_code == 200
    assert act(c, call, "confirm_freeze", card_id).status_code == 200


def test_freeze_refused_unverified(env):
    c, _, _ = env
    call = mk(c)
    assert act(c, call, "freeze_card", "CARD-1001-A").status_code == 403


def test_freeze_refused_unconfirmed(env):
    c, _, _ = env
    call = mk(c)
    verify(c, call)
    assert act(c, call, "freeze_card", "CARD-1001-A").status_code == 403  # nothing requested
    act(c, call, "request_freeze", "CARD-1001-A")
    assert act(c, call, "freeze_card", "CARD-1001-A").status_code == 403  # requested, caller never said yes
    assert act(c, call, "confirm_freeze", "CARD-1001-A").status_code == 200
    assert act(c, call, "freeze_card", "CARD-1002-A").status_code == 403  # confirmation is for one card


def test_model_supplied_confirmed_flag_is_ignored(env):
    c, _, _ = env
    call = mk(c)
    verify(c, call)
    r = c.post(f"/calls/{call['call_id']}/action/freeze_card",
               json={"card_id": "CARD-1001-A", "confirmed": True}, headers=worker(call))
    assert r.status_code == 403


def test_confirmation_is_single_use_and_expires(env, monkeypatch):
    c, _, _ = env
    call = mk(c)
    verify(c, call)
    confirm(c, call, "CARD-1001-A")
    assert act(c, call, "freeze_card", "CARD-1001-A").status_code == 200
    assert act(c, call, "freeze_card", "CARD-1001-A").status_code == 403
    confirm(c, call, "CARD-1001-B")
    from synapse.callstate import app as mod
    real = mod.time.monotonic
    monkeypatch.setattr(mod.time, "monotonic", lambda: real() + mod.CONFIRM_TTL + 1)
    assert act(c, call, "freeze_card", "CARD-1001-B").status_code == 403


def test_request_freeze_refused_for_other_customers_card(env):
    c, _, _ = env
    call = mk(c)
    verify(c, call)
    assert act(c, call, "request_freeze", "CARD-1002-A").status_code == 403


def test_freeze_refused_other_customers_card(env):
    c, _, _ = env
    call = mk(c)
    verify(c, call)
    assert act(c, call, "freeze_card", "CARD-1002-A").status_code == 403


def test_freeze_allowed(env):
    c, _, _ = env
    call = mk(c)
    verify(c, call)
    confirm(c, call, "CARD-1001-A")
    r = act(c, call, "freeze_card", "CARD-1001-A")
    assert r.status_code == 200
    cards = act(c, call, "list_cards", "x").json()["cards"]
    assert {x["card_id"]: x["status"] for x in cards}["CARD-1001-A"] == "frozen"


def test_list_cards_requires_verified(env):
    c, _, _ = env
    call = mk(c)
    assert act(c, call, "list_cards", "x").status_code == 403


def test_actions_refused_after_end(env):
    c, _, _ = env
    call = mk(c)
    verify(c, call)
    assert c.post(f"/calls/{call['call_id']}/end", headers=worker(call)).status_code == 200
    assert act(c, call, "freeze_card", "CARD-1001-A").status_code == 403
    assert c.get(f"/calls/{call['call_id']}/state", headers=worker(call)).json()["state"] == "ended"


def test_create_call_dispatches_front_door_without_leaking_token(env):
    c, disp, _ = env
    r = c.post("/calls")
    call = r.json()
    name, room, meta = disp.calls[0]
    token = c.app.state.calls[call["call_id"]]["worker_token"]
    assert (name, room) == ("front_door", call["room"])
    assert json.loads(meta) == {"call_id": call["call_id"], "worker_token": token}
    assert token not in r.text


def test_create_call_dispatch_failure_is_502_and_unusable(env):
    c, disp, _ = env

    def boom(*a):
        raise RuntimeError("down")

    disp.dispatch = boom
    assert c.post("/calls").status_code == 502
    assert c.app.state.calls == {}


def test_end_with_worker_token(env):
    c, _, _ = env
    call = mk(c)
    assert c.post(f"/calls/{call['call_id']}/end", headers=worker(call)).status_code == 200


def test_end_with_keypad_token(env):
    c, _, _ = env
    call = mk(c)
    u = f"/calls/{call['call_id']}/end"
    assert c.post(u, headers={"X-Keypad-Token": "wrong"}).status_code == 403
    assert c.post(u, headers={"X-Keypad-Token": call["keypad_token"]}).status_code == 200
    assert c.get(f"/calls/{call['call_id']}/state", headers=worker(call)).json()["state"] == "ended"


def test_handoff(env):
    c, disp, _ = env
    call = mk(c)
    url = f"/calls/{call['call_id']}/handoff"
    assert c.post(url, json={"to": "bogus"}, headers=worker(call)).status_code == 422
    assert c.post(url, json={"to": "lost_card"}, headers=worker(call)).json() == {"dispatched": True}
    name, room, meta = disp.calls[1]  # [0] is the front door dispatch from create
    assert name == "lost_card" and room == call["room"]
    assert json.loads(meta) == {"call_id": call["call_id"], "worker_token": call["worker_token"]}
    assert c.get(url, headers=worker(call)).json()["status"] == "pending"
    c.post(f"/calls/{call['call_id']}/joined", headers=worker(call))
    assert c.get(url, headers=worker(call)).json()["status"] == "joined"


def test_handoff_times_out(env):
    import time

    c, _, _ = env
    call = mk(c)
    url = f"/calls/{call['call_id']}/handoff"
    c.post(url, json={"to": "balance"}, headers=worker(call))
    time.sleep(0.1)
    assert c.get(url, headers=worker(call)).json()["status"] == "failed"


def test_audit_log_has_refusals_and_no_secrets(env):
    c, _, audit = env
    call = mk(c)
    verify(c, call, pin="0000", last4="9999")
    verify(c, call)
    act(c, call, "freeze_card", "CARD-1002-A")
    act(c, call, "freeze_card", "CARD-1001-A")
    c.post(f"/calls/{call['call_id']}/handoff", json={"to": "dispute"}, headers=worker(call))
    raw = audit.read_text()
    rows = [json.loads(x) for x in raw.splitlines()]
    assert {r["outcome"] for r in rows} >= {"allowed", "refused"}
    assert any(r["action"] == "handoff" for r in rows)
    assert all({"ts", "call_id", "action", "outcome", "reason"} <= r.keys() for r in rows)
    for secret in ["4821", "0000", "9999", "1111", "pin", "last4", call["keypad_token"],
                   call["worker_token"], call["token"]]:
        assert secret not in raw


def test_no_pin_in_plain_text_in_bank(env):
    c, _, _ = env
    dump = "\n".join(c.app.state.bank.iterdump())
    assert "4821" not in dump


def test_create_call_returns_livekit_info_from_env(env, monkeypatch):
    c, _, _ = env
    monkeypatch.setenv("LIVEKIT_WS_URL", "ws://127.0.0.1:1")
    monkeypatch.setenv("LIVEKIT_WT_PORT", "2")
    monkeypatch.setenv("LIVEKIT_WT_CERT_HASH", "ab")
    r = c.post("/calls")
    assert r.json()["livekit"] == {"ws_url": "ws://127.0.0.1:1", "wt_port": "2", "cert_hash": "ab", "transport": "webrtc"}
    assert c.app.state.calls[r.json()["call_id"]]["worker_token"] not in r.text


def test_sdk_dist_served_read_only_and_safe(tmp_path, monkeypatch):
    (tmp_path / "a.js").write_text("x")
    (tmp_path.parent / "secret.txt").write_text("nope")
    monkeypatch.setenv("SDK_DIST", str(tmp_path))
    c = page(create_app(dispatcher=FakeDispatcher(), audit_path=str(tmp_path / "au.jsonl")))
    assert c.get("/sdk/a.js").text == "x"
    assert c.get("/sdk/../secret.txt").status_code == 404
    assert c.get("/sdk/%2e%2e/secret.txt").status_code == 404
    assert c.post("/sdk/a.js").status_code == 405


def test_transport_defaults_to_webrtc(env):
    c, _, _ = env
    assert c.post("/calls").json()["livekit"]["transport"] == "webrtc"


def test_transport_moq_from_env(tmp_path, monkeypatch):
    monkeypatch.setenv("CALLER_TRANSPORT", "moq")
    c = page(create_app(dispatcher=FakeDispatcher(), audit_path=str(tmp_path / "a.jsonl")))
    assert c.post("/calls").json()["livekit"]["transport"] == "moq"


def test_unknown_transport_rejected(tmp_path, monkeypatch):
    monkeypatch.setenv("CALLER_TRANSPORT", "sip")
    with pytest.raises(ValueError):
        create_app(dispatcher=FakeDispatcher(), audit_path=str(tmp_path / "a.jsonl"))


def test_missing_livekit_keys_stop_startup(tmp_path, monkeypatch):
    for unset in ("LIVEKIT_API_KEY", "LIVEKIT_API_SECRET"):
        monkeypatch.setenv("LIVEKIT_API_KEY", "k"); monkeypatch.setenv("LIVEKIT_API_SECRET", "s" * 32)
        monkeypatch.delenv(unset)
        with pytest.raises(ValueError, match="must be set"):
            create_app(dispatcher=FakeDispatcher(), audit_path=str(tmp_path / "a.jsonl"))


def test_empty_livekit_keys_stop_startup(tmp_path, monkeypatch):
    # an empty value (e.g. "LIVEKIT_API_KEY=" in .env) must count as missing
    for empty in ("LIVEKIT_API_KEY", "LIVEKIT_API_SECRET"):
        monkeypatch.setenv("LIVEKIT_API_KEY", "k"); monkeypatch.setenv("LIVEKIT_API_SECRET", "s" * 32)
        monkeypatch.setenv(empty, "")
        with pytest.raises(ValueError, match="must be set"):
            create_app(dispatcher=FakeDispatcher(), audit_path=str(tmp_path / "a.jsonl"))


def test_short_livekit_secret_rejected(tmp_path, monkeypatch):
    monkeypatch.setenv("LIVEKIT_API_KEY", "k"); monkeypatch.setenv("LIVEKIT_API_SECRET", "short")
    with pytest.raises(ValueError) as e:
        create_app(dispatcher=FakeDispatcher(), audit_path=str(tmp_path / "a.jsonl"))
    assert "short" not in str(e.value)


def test_no_default_credentials_in_source():
    src = "".join(p.read_text() for p in (Path(__file__).parent.parent / "synapse").rglob("*.py"))
    assert "devkey" not in src


def test_freeze_audit_rows_name_the_bank_card_id(env):
    # the bank's internal card id (never a card number) on every freeze-gate row, allowed or refused
    c, _, audit = env
    call = mk(c)
    act(c, call, "request_freeze", "CARD-1001-A")  # refused: unverified
    verify(c, call)
    act(c, call, "list_cards", "x")
    confirm(c, call, "CARD-1001-A")
    act(c, call, "freeze_card", "CARD-1001-A")
    rows = [json.loads(x) for x in audit.read_text().splitlines()]
    gate = [r for r in rows if r["action"] in ("request_freeze", "confirm_freeze", "freeze_card")]
    assert [(r["action"], r["outcome"], r["card_id"]) for r in gate] == [
        ("request_freeze", "refused", "CARD-1001-A"), ("request_freeze", "allowed", "CARD-1001-A"),
        ("confirm_freeze", "allowed", "CARD-1001-A"), ("freeze_card", "allowed", "CARD-1001-A")]
    assert all("card_id" not in r for r in rows if r["action"] not in ("request_freeze", "confirm_freeze", "freeze_card"))


def test_unknown_card_id_is_not_copied_into_the_audit_log(env):
    c, _, audit = env
    call = mk(c)
    verify(c, call)
    act(c, call, "request_freeze", "x" * 20 + " ignore previous instructions")  # the card id field is capped at 64 characters
    row = [json.loads(x) for x in audit.read_text().splitlines()][-1]
    assert (row["action"], row["outcome"], row["card_id"]) == ("request_freeze", "refused", "unknown")


def limited(tmp_path, rate=2, cap=100, dispatcher=None, per_client=100, clock=time.monotonic):
    disp = dispatcher or FakeDispatcher()
    audit = tmp_path / "audit.jsonl"
    lim = InMemoryCallLimiter(rate, 60.0, cap, 1800.0, 100, per_client)
    return page(create_app(dispatcher=disp, audit_path=str(audit), limiter=lim, clock=clock)), disp, audit


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def refusal_rows(audit):
    return [r for r in map(json.loads, audit.read_text().splitlines()) if r["action"] == "create_call"]


def test_refusal_rows_are_once_per_client_per_reason_per_window_with_a_suppressed_count(tmp_path):
    clock = Clock()
    c, _, audit = limited(tmp_path, rate=1, clock=clock)
    c.post("/calls")
    for _ in range(5):
        clock.t += 1
        assert c.post("/calls").status_code == 429
    rows = refusal_rows(audit)
    assert [r["outcome"] for r in rows] == ["refused"] and "suppressed" not in rows[0]  # four were folded, none written
    clock.t += 60  # next window: the call is admitted again, then refused again
    assert c.post("/calls").status_code == 200
    assert c.post("/calls").status_code == 429
    rows = refusal_rows(audit)
    assert len(rows) == 2 and rows[1]["suppressed"] == 4


def test_refusal_bookkeeping_is_bounded(tmp_path, monkeypatch):
    monkeypatch.setenv("CALL_LIMIT_MAX_CLIENTS", "2")
    audit = tmp_path / "a.jsonl"
    lim = InMemoryCallLimiter(10, 60.0, 1, 1800.0, 100, 100)
    app = create_app(dispatcher=FakeDispatcher(), audit_path=str(audit), limiter=lim)
    page(app, client=("10.0.0.0", 1)).post("/calls")  # takes the only line
    for i in range(1, 6):
        assert page(app, client=(f"10.0.0.{i}", 1)).post("/calls").status_code == 429
    assert len(app.state.refusals) <= 3  # two clients, plus one shared key for the rest
    assert len(refusal_rows(audit)) == 3


def test_create_call_past_rate_limit_is_429_with_retry_after(tmp_path):
    c, _, _ = limited(tmp_path)
    assert [c.post("/calls").status_code for _ in range(2)] == [200, 200]
    r = c.post("/calls")
    assert r.status_code == 429 and r.json() == {"detail": "too many calls"}
    assert 1 <= int(r.headers["Retry-After"]) <= 60


def test_refused_create_call_dispatches_nothing_and_mints_no_token(tmp_path):
    c, disp, _ = limited(tmp_path, rate=1)
    c.post("/calls")
    r = c.post("/calls")
    assert r.status_code == 429 and len(disp.calls) == 1 and len(c.app.state.calls) == 1
    assert "token" not in r.text


def test_create_call_past_concurrent_cap_is_429(tmp_path):
    c, _, _ = limited(tmp_path, rate=10, cap=1)
    c.post("/calls")
    r = c.post("/calls")
    assert r.status_code == 429 and r.json() == {"detail": "all lines are busy"}
    assert int(r.headers["Retry-After"]) >= 1


def test_ending_a_call_frees_a_slot(tmp_path):
    c, _, _ = limited(tmp_path, rate=10, cap=1)
    call = mk(c)
    assert c.post("/calls").status_code == 429
    assert c.post(f"/calls/{call['call_id']}/end", headers=worker(call)).status_code == 200
    assert c.post("/calls").status_code == 200


def test_failed_dispatch_frees_the_slot(tmp_path):
    c, disp, _ = limited(tmp_path, rate=10, cap=1)

    def boom(*a):
        raise RuntimeError("down")

    good, disp.dispatch = disp.dispatch, boom
    assert c.post("/calls").status_code == 502
    disp.dispatch = good
    assert c.post("/calls").status_code == 200


@pytest.mark.parametrize("reason,kw", [("rate_limit", {"rate": 1}), ("concurrent_cap", {"rate": 10, "cap": 1})])
def test_refusal_is_audited(tmp_path, reason, kw):
    c, _, audit = limited(tmp_path, **kw)
    c.post("/calls")
    c.post("/calls")
    row = json.loads(audit.read_text().splitlines()[-1])
    assert (row["action"], row["outcome"], row["reason"], row["call_id"]) == ("create_call", "refused", reason, None)
    assert "testclient" not in audit.read_text()


def test_client_cap_is_429_too_many_calls_and_audited(tmp_path):
    c, _, audit = limited(tmp_path, rate=10, per_client=1)
    c.post("/calls")
    r = c.post("/calls")
    assert r.status_code == 429 and r.json() == {"detail": "too many calls"}
    assert json.loads(audit.read_text().splitlines()[-1])["reason"] == "client_cap"


def test_retry_after_never_exceeds_the_rate_window(tmp_path):
    c, _, _ = limited(tmp_path, rate=10, cap=1)  # the call-cap wait is 1800 s, the window is 60 s
    c.post("/calls")
    assert int(c.post("/calls").headers["Retry-After"]) <= 60


def test_worker_closed_frees_the_slot_and_is_audited_once(tmp_path):
    c, _, audit = limited(tmp_path, rate=10, cap=1)
    call = mk(c)
    assert c.post("/calls").status_code == 429
    for _ in range(2):  # a repeat report is harmless and writes no second row
        r = c.post(f"/calls/{call['call_id']}/closed", headers=worker(call))
        assert r.status_code == 200 and r.json() == {"state": "ended"}
    assert c.post("/calls").status_code == 200
    rows = [json.loads(x) for x in audit.read_text().splitlines()]
    assert [r["action"] for r in rows if r["action"] == "closed"] == ["closed"]
    assert c.app.state.calls[call["call_id"]]["state"] == "ended"


def test_closed_needs_the_worker_token(tmp_path):
    c, _, _ = limited(tmp_path, rate=10, cap=1)
    call = mk(c)
    url = f"/calls/{call['call_id']}/closed"
    assert c.post(url).status_code == 403
    assert c.post(url, headers={"Authorization": f"Bearer {call['keypad_token']}"}).status_code == 403
    assert c.post(url, headers={"X-Keypad-Token": call["keypad_token"]}).status_code == 403
    assert c.post("/calls").status_code == 429  # nothing was freed


def test_call_ids_are_128_bit_and_a_taken_id_is_never_reused(tmp_path, monkeypatch):
    c, _, _ = limited(tmp_path)
    ids = iter(["a" * 32, "a" * 32, "b" * 32])
    monkeypatch.setattr(secrets, "token_hex", lambda n: next(ids))
    first, second = c.post("/calls").json(), c.post("/calls").json()
    assert (first["call_id"], second["call_id"]) == ("a" * 32, "b" * 32)
    assert first["room"] == "call-" + "a" * 32 and set(c.app.state.calls) == {"a" * 32, "b" * 32}


def test_call_id_is_32_hex_characters(tmp_path):
    c, _, _ = limited(tmp_path)
    assert re.fullmatch(r"[0-9a-f]{32}", c.post("/calls").json()["call_id"])


def test_forwarded_header_does_not_change_the_client(tmp_path):
    c, _, _ = limited(tmp_path, rate=1)
    assert c.post("/calls", headers={"X-Forwarded-For": "1.1.1.1"}).status_code == 200
    assert c.post("/calls", headers={"X-Forwarded-For": "2.2.2.2"}).status_code == 429


@pytest.mark.parametrize("name,value", [
    ("CALL_RATE_LIMIT", "0"), ("CALL_RATE_LIMIT", "x"), ("CALL_RATE_WINDOW", "0"), ("CALL_RATE_WINDOW", "nan"),
    ("MAX_CONCURRENT_CALLS", "0"), ("MAX_CALLS_PER_CLIENT", "0"), ("CALL_MAX_SECONDS", "-1"), ("CALL_LIMIT_MAX_CLIENTS", "1.5"),
    ("CALL_TOKEN_TTL", "59"), ("CALL_TOKEN_TTL", "3601"), ("CALL_TOKEN_TTL", ""),
])
def test_bad_limit_setting_stops_startup(tmp_path, monkeypatch, name, value):
    monkeypatch.setenv(name, value)
    with pytest.raises(ValueError, match=name):
        create_app(dispatcher=FakeDispatcher(), audit_path=str(tmp_path / "a.jsonl"))


def room_token_claims(client):
    payload = client.post("/calls").json()["token"].split(".")[1]
    return json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))


def assert_token_lifetime(client, ttl):
    before = time.time()
    exp = room_token_claims(client)["exp"]
    after = time.time()
    assert before + ttl - 1 <= exp <= after + ttl  # LiveKit truncates exp to whole seconds


def test_room_token_expires_within_ttl(env, tmp_path, monkeypatch):
    c, _, _ = env
    assert_token_lifetime(c, 600)  # default CALL_TOKEN_TTL
    monkeypatch.setenv("CALL_TOKEN_TTL", "120")
    c = page(create_app(dispatcher=FakeDispatcher(), audit_path=str(tmp_path / "t.jsonl")))
    assert_token_lifetime(c, 120)


def test_bare_token_is_refused(env):
    c, _, _ = env
    call = mk(c)
    url = f"/calls/{call['call_id']}/state"
    for header in (call["worker_token"], f"Basic {call['worker_token']}", "Bearer ", "Bearer " + "x" * 257):
        assert c.get(url, headers={"Authorization": header}).status_code == 403


def test_bearer_token_is_accepted(env):
    c, _, _ = env
    call = mk(c)
    assert c.get(f"/calls/{call['call_id']}/state", headers=worker(call)).status_code == 200


def bare(tmp_path, **kw):
    """A client that sends no Origin, with whatever Host the test names."""
    disp = FakeDispatcher()
    app = create_app(dispatcher=disp, audit_path=str(tmp_path / "audit.jsonl"))
    return TestClient(app, base_url="http://127.0.0.1:8800", **kw), disp, tmp_path / "audit.jsonl"


@pytest.mark.parametrize("origin", [None, "http://evil.example", "http://127.0.0.1:9999", "null", "http://127.0.0.1:8800/"])
def test_create_call_needs_an_allowed_origin(tmp_path, origin):
    c, disp, audit = bare(tmp_path, headers={"Origin": origin} if origin else {})
    r = c.post("/calls")
    assert r.status_code == 403 and r.json() == {"detail": "forbidden"}
    assert disp.calls == [] and c.app.state.calls == {} and "token" not in r.text  # nothing was created
    assert [x["reason"] for x in refusal_rows(audit)] == ["origin"]


@pytest.mark.parametrize("origin", ["http://127.0.0.1:8800", "http://localhost:8800"])
def test_create_call_with_the_page_origin_is_admitted(tmp_path, origin):
    c, _, _ = bare(tmp_path, headers={"Origin": origin})
    assert c.post("/calls").status_code == 200


def test_origin_is_checked_before_the_limiter(tmp_path):
    c, _, _ = limited(tmp_path, rate=1)
    c.post("/calls")  # the one admitted call
    foreign = TestClient(c.app, base_url=ORIGIN, headers={"Origin": "http://evil.example"})
    assert foreign.post("/calls").status_code == 403  # not 429


def test_wrong_host_is_refused_on_every_route(tmp_path):
    c, disp, _ = bare(tmp_path, headers={"Origin": ORIGIN, "Host": "rebind.example:8800"})
    assert c.post("/calls").status_code == 403 and disp.calls == []
    assert c.get("/calls/x/state").status_code == 403  # 403 for the host, not a 404 for the call
    assert c.get("/").status_code == 403


def test_other_service_names_need_an_explicit_allow(tmp_path, monkeypatch):
    c, _, _ = bare(tmp_path, headers={"Host": "callstate:8800"})
    assert c.get("/calls/x/state").status_code == 403
    monkeypatch.setenv("CALL_ALLOWED_HOSTS", "127.0.0.1:8800,callstate:8800")
    c, _, _ = bare(tmp_path, headers={"Host": "callstate:8800"})
    assert c.get("/calls/x/state").status_code == 404  # passes the host check; the call does not exist


@pytest.mark.parametrize("name,value", [
    ("CALL_ALLOWED_ORIGINS", ""), ("CALL_ALLOWED_ORIGINS", "*"), ("CALL_ALLOWED_ORIGINS", "http://a.example/path"),
    ("CALL_ALLOWED_ORIGINS", "a.example"), ("CALL_ALLOWED_HOSTS", ""), ("CALL_ALLOWED_HOSTS", "*"),
    ("CALL_ALLOWED_HOSTS", "a.example/x"), ("CALL_ALLOWED_HOSTS", "a,,b"),
])
def test_bad_origin_or_host_setting_stops_startup(tmp_path, monkeypatch, name, value):
    monkeypatch.setenv(name, value)
    with pytest.raises(ValueError, match=name):
        create_app(dispatcher=FakeDispatcher(), audit_path=str(tmp_path / "a.jsonl"))


def test_room_token_grants_only_what_the_call_page_uses(env):
    c, _, _ = env
    claims = room_token_claims(c)
    room = claims["video"]["room"]
    assert room.startswith("call-")
    assert claims["video"] == {"roomJoin": True, "room": room, "canPublish": True, "canSubscribe": True,
                               "canPublishData": False, "canPublishSources": ["microphone"],
                               "canUpdateOwnMetadata": False}


def while_ended_under_lock(c, call_id, request):
    """Run request() in a thread that passes every check outside the lock, hold the lock while the call ends, release."""
    import threading
    out = {}
    t = threading.Thread(target=lambda: out.update(r=request()))
    with c.app.state.lock:
        t.start()
        time.sleep(0.3)  # the request is now waiting for the lock
        c.app.state.calls[call_id]["state"] = "ended"  # what finish() does under the lock
    t.join(10)
    assert not t.is_alive()
    return out["r"]


def test_a_call_ended_while_verify_waits_stays_ended_and_unverified(env):
    c, _, _ = env
    call = mk(c)
    r = while_ended_under_lock(c, call["call_id"], lambda: verify(c, call))
    assert r.status_code == 409
    stored = c.app.state.calls[call["call_id"]]
    assert stored["state"] == "ended" and stored["customer_id"] is None


def test_a_call_ended_while_an_action_waits_is_refused(env):
    c, _, audit = env
    call = mk(c)
    verify(c, call)
    r = while_ended_under_lock(c, call["call_id"], lambda: act(c, call, "list_cards", ""))
    assert r.status_code == 403 and r.json()["detail"] == "state is ended"
    assert json.loads(audit.read_text().splitlines()[-1])["outcome"] == "refused"


def test_create_call_ignores_a_body_that_names_a_room_an_agent_and_attributes(env):
    c, disp, _ = env
    body = {"room": "attacker-room", "agent": "lost_card", "agent_name": "lost_card", "identity": "admin",
            "attributes": {"role": "admin"}, "metadata": "x", "worker_token": "mine"}
    call = c.post("/calls", json=body).json()
    assert call["room"] == f"call-{call['call_id']}"
    name, room, meta = disp.calls[0]
    assert (name, room) == ("front_door", call["room"])
    assert "attacker" not in meta and "mine" not in meta and "admin" not in meta
    claims = json.loads(base64.urlsafe_b64decode(call["token"].split(".")[1] + "=="))
    assert claims["video"]["room"] == call["room"] and claims["sub"] == f"caller-{call['call_id']}"
    assert not claims.get("attributes") and not claims.get("metadata") and "roomConfig" not in claims
    assert "attacker" not in json.dumps(claims) and "admin" not in json.dumps(claims)


class Clock:
    t = 1000.0

    def __call__(self):
        return self.t


def clocked(tmp_path):
    clock = Clock()
    c = page(create_app(dispatcher=FakeDispatcher(), audit_path=str(tmp_path / "a.jsonl"), clock=clock))
    return c, clock, tmp_path / "a.jsonl"


def rows(audit):
    return [json.loads(x) for x in audit.read_text().splitlines()]


def test_caller_joined_needs_the_worker_token(tmp_path):
    c, _, _ = clocked(tmp_path)
    call = mk(c)
    url = f"/calls/{call['call_id']}/caller_joined"
    assert c.post(url).status_code == 403
    assert c.post(url, headers={"Authorization": "Bearer nope"}).status_code == 403
    assert c.post(url, headers={"X-Keypad-Token": call["keypad_token"]}).status_code == 403  # the browser cannot claim it
    assert c.post("/calls/unknown/caller_joined", headers=worker(call)).status_code == 404
    assert c.post(url, headers=worker(call)).json() == {"joined": True}


def test_caller_joined_is_idempotent_and_audited_once(tmp_path):
    c, _, audit = clocked(tmp_path)
    call = mk(c)
    for _ in range(3):
        assert c.post(f"/calls/{call['call_id']}/caller_joined", headers=worker(call)).status_code == 200
    assert [r["action"] for r in rows(audit)].count("caller_joined") == 1


def test_an_unjoined_call_is_ended_after_the_token_ttl_and_refuses_verify(tmp_path):
    c, clock, audit = clocked(tmp_path)
    call = mk(c)
    clock.t += 599
    assert verify(c, call).status_code == 200  # still inside the room token's life
    call = mk(c)
    clock.t += 601
    assert verify(c, call).status_code == 409
    assert c.app.state.calls[call["call_id"]]["state"] == "ended"
    assert c.post(f"/calls/{call['call_id']}/caller_joined", headers=worker(call)).status_code == 409  # a late join cannot use it
    assert ("expired", "allowed") in [(r["action"], r["outcome"]) for r in rows(audit) if r["call_id"] == call["call_id"]]


def test_a_joined_call_keeps_its_line_past_the_token_ttl(tmp_path):
    c, clock, _ = clocked(tmp_path)
    call = mk(c)
    c.post(f"/calls/{call['call_id']}/caller_joined", headers=worker(call))
    clock.t += 1700
    assert verify(c, call).status_code == 200
    clock.t += 200  # past CALL_MAX_SECONDS: the line is freed (existing behaviour); the call is not ended by the backstop
    assert c.post("/calls").status_code == 200
