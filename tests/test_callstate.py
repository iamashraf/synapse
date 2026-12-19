from synapse.callstate import pgconn
import base64
import copy
import sqlite3
import json
import re
import secrets
import time

import pytest
from fastapi.testclient import TestClient

from synapse.callstate.app import create_app
from synapse.callstate.limits import InMemoryCallLimiter
from synapse.callstate.store import Store
from scan_roots import SYNAPSE, scan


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
    app = create_app(dispatcher=disp, audit_path=str(audit), dispatch_sleep=lambda s: None)
    return page(app), disp, audit


def new_call(c):
    return c.post("/calls").json()


def verify(c, call, pin="4821", cid="C1001", last4="1111", token=None, join=True):
    if join and c.app.state.calls[call["call_id"]].get("caller_sid") is None:  # verify needs a recorded participant
        c.post(f"/calls/{call['call_id']}/caller_joined", json={"sid": "PA_first"}, headers=worker(call))
    return c.post(
        f"/calls/{call['call_id']}/verify",
        json={"customer_id": cid, "pin": pin, "card_last4": last4},
        headers={"X-Keypad-Token": token or call["keypad_token"]},
    )


def worker(call, sid="PA_first"):
    return {"Authorization": f"Bearer {call['worker_token']}", "X-Caller-Sid": sid}


def test_create_call(env):
    c, _, _ = env
    call = new_call(c)
    assert call["room"] == f"call-{call['call_id']}"
    assert call["token"] and call["keypad_token"]


def test_worker_token_not_returned_to_browser(env):
    c, _, _ = env
    assert "worker_token" not in c.post("/calls").json()


# the browser never sees worker_token, so tests read it server-side
def mk(c, join=True):
    call = new_call(c)
    call["worker_token"] = c.app.state.calls[call["call_id"]]["worker_token"]
    if join:  # the first participant is recorded before anything else works
        c.post(f"/calls/{call['call_id']}/caller_joined", json={"sid": "PA_first"}, headers=worker(call))
    return call


def test_verify_success_and_state(env):
    c, _, _ = env
    call = mk(c)
    assert verify(c, call).status_code == 200
    s = c.get(f"/calls/{call['call_id']}/state", headers=worker(call)).json()
    assert s == {"state": "verified", "tier": "strong_verified", "agent": "front_door", "customer_id": "C1001", "forget_ok": True,
               "episode": {"intent": "", "done": [], "pending": [], "hops": 0}}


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
    assert verify(c, mk(c)).status_code == 401  # a locked id answers like a wrong PIN
    assert verify(c, a).status_code == 401


@pytest.mark.real_scrypt
def test_pins_and_dates_hash_at_the_production_cost():
    """Every other test hashes at a cheap cost (conftest.py cheap_scrypt): this one holds the real one."""
    import hashlib

    import synapse.callstate.app as cs
    salt = bytes(range(16))
    assert cs._scrypt("4821", salt) == hashlib.scrypt(b"4821", salt=salt, n=2**14, r=8, p=1)


def test_locked_and_unknown_ids_do_the_same_scrypt_work_as_a_wrong_pin(env, monkeypatch):
    """No timing oracle: unknown, locked and wrong-PIN answers each cost one scrypt, and the bodies do not change."""
    import synapse.callstate.app as cs
    c, _, _ = env
    n = []
    real = cs._scrypt
    monkeypatch.setattr(cs, "_scrypt", lambda *a: (n.append(1), real(*a))[1])
    call = mk(c)
    r_wrong = verify(c, call, pin="0000")
    assert (r_wrong.status_code, len(n)) == (401, 1)
    n.clear()
    r_unknown = verify(c, call, pin="0000", cid="C9999")
    assert (r_unknown.status_code, r_unknown.json(), len(n)) == (401, r_wrong.json(), 1)
    verify(c, call, pin="0000")
    verify(c, call, pin="0000")  # locked now
    n.clear()
    r_locked = verify(c, mk(c), pin="4821")
    assert (r_locked.status_code, r_locked.json(), len(n)) == (401, r_wrong.json(), 1)


def test_raw_call_state_answers_wrong_unknown_and_locked_alike(env):
    """No account oracle at call-state itself: status, body and headers of a wrong PIN, an unknown id and a locked id are equal."""
    c, _, _ = env
    call = mk(c)

    def answer(cid, pin="0000"):
        r = verify(c, call, pin=pin, cid=cid)
        return r.status_code, r.json(), {k: v for k, v in r.headers.items() if k != "content-length"}
    wrong = answer("C1002")
    assert wrong[0] == 401 and wrong[1] == {"detail": "verification failed"}
    assert answer("C9999") == wrong
    for _ in range(3):
        answer("C1001")
    assert answer("C1001") == wrong
    assert answer("C1001", pin="4821") == wrong  # the lock holds, and the right PIN is not told apart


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


def act(c, call, name, card=""):
    return c.post(f"/calls/{call['call_id']}/action/{name}", json={"card": card}, headers=worker(call))


def confirm(c, call, card):
    assert act(c, call, "request_freeze", card).status_code == 200
    assert act(c, call, "confirm_freeze", card).status_code == 200


def handoff(c, call, to, verified=True):
    # a specialist needs a verified caller: the helper verifies on the keypad first (a refused handoff is tested with verified=False)
    if verified and record(c, call)["tier"] == "unverified":
        assert verify(c, call).status_code == 200
    return c.post(f"/calls/{call['call_id']}/handoff", json={"to": to}, headers=worker(call))


def joined(c, call, agent):
    return c.post(f"/calls/{call['call_id']}/joined", json={"agent": agent}, headers=worker(call))


def to_specialist(c, call, name="lost_card"):
    assert handoff(c, call, name).status_code == 200
    assert joined(c, call, name).status_code == 200


def record(c, call):
    return c.get(f"/calls/{call['call_id']}/record", headers=worker(call)).json()


def test_freeze_refused_unverified(env):
    c, _, _ = env
    call = mk(c)
    assert act(c, call, "freeze_card", "card-1").status_code == 403


def test_freeze_refused_unconfirmed(env):
    c, _, _ = env
    call = mk(c)
    verify(c, call)
    to_specialist(c, call)
    assert act(c, call, "freeze_card", "card-1").status_code == 403  # nothing requested
    act(c, call, "request_freeze", "card-1")
    assert act(c, call, "freeze_card", "card-1").status_code == 403  # requested, caller never said yes
    assert act(c, call, "confirm_freeze", "card-1").status_code == 200
    assert act(c, call, "freeze_card", "card-2").status_code == 403  # confirmation is for one card


def test_model_supplied_confirmed_flag_is_ignored(env):
    c, _, _ = env
    call = mk(c)
    verify(c, call)
    to_specialist(c, call)
    r = c.post(f"/calls/{call['call_id']}/action/freeze_card",
               json={"card": "card-1", "confirmed": True}, headers=worker(call))
    # ActionBody forbids unknown keys (tools lane item d): the flag is refused before the policy even reads the body (was 403)
    assert r.status_code == 422
    assert c.app.state.bank.execute("SELECT status FROM cards WHERE card_id='CARD-1001-A'").fetchone()[0] != "frozen"


def test_confirmation_is_single_use_and_expires(env, monkeypatch):
    c, _, _ = env
    call = mk(c)
    verify(c, call)
    to_specialist(c, call)
    confirm(c, call, "card-1")
    assert act(c, call, "freeze_card", "card-1").status_code == 200
    assert act(c, call, "freeze_card", "card-1").status_code == 403
    confirm(c, call, "card-2")
    from synapse.callstate import app as mod
    real = mod.time.monotonic
    monkeypatch.setattr(mod.time, "monotonic", lambda: real() + mod.CONFIRM_TTL + 1)
    assert act(c, call, "freeze_card", "card-2").status_code == 403


def test_request_freeze_refused_for_other_customers_card(env):
    c, _, _ = env
    call = mk(c)
    verify(c, call)
    to_specialist(c, call)
    assert act(c, call, "request_freeze", "card-3").status_code == 403
    assert act(c, call, "request_freeze", "card-3").json()["detail"] == "unknown card"


def test_freeze_refused_other_customers_card(env):
    c, _, _ = env
    call = mk(c)
    verify(c, call)
    to_specialist(c, call)
    assert act(c, call, "freeze_card", "card-3").status_code == 403


def test_freeze_allowed(env):
    c, _, _ = env
    call = mk(c)
    verify(c, call)
    to_specialist(c, call)
    confirm(c, call, "card-1")
    r = act(c, call, "freeze_card", "card-1")
    assert r.status_code == 200
    cards = act(c, call, "list_cards").json()["cards"]
    assert {x["card"]: x["status"] for x in cards}["card-1"] == "frozen"


def test_list_cards_requires_verified(env):
    c, _, _ = env
    call = mk(c)
    assert act(c, call, "list_cards").status_code == 403


def test_actions_refused_after_end(env):
    c, _, _ = env
    call = mk(c)
    verify(c, call)
    to_specialist(c, call)
    assert c.post(f"/calls/{call['call_id']}/end", headers=worker(call)).status_code == 200
    assert act(c, call, "freeze_card", "card-1").status_code == 403
    assert c.get(f"/calls/{call['call_id']}/state", headers=worker(call)).json()["state"] == "ended"


def test_create_call_dispatches_agent_without_leaking_token(env):
    c, disp, _ = env
    r = c.post("/calls")
    call = r.json()
    name, room, meta = disp.calls[0]
    token = c.app.state.calls[call["call_id"]]["worker_token"]
    assert (name, room) == ("agent", call["room"])
    assert json.loads(meta) == {"call_id": call["call_id"], "worker_token": token, "resume": False, "channel": "voice"}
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


def test_audit_log_has_refusals_and_no_secrets(env):
    c, _, audit = env
    call = mk(c)
    verify(c, call, pin="0000", last4="9999")
    verify(c, call)
    act(c, call, "freeze_card", "card-3")
    act(c, call, "freeze_card", "card-1")
    handoff(c, call, "dispute")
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
    # iterdump writes blobs as hex, so random salt bytes could spell the PIN by chance: check each stored value by type
    # (a text value must not contain the PIN; a blob must not be the PIN itself, which a 16-byte salt never is)
    bank = c.app.state.bank
    tables = pgconn.tables(bank)
    values = [v for t in tables for row in bank.execute(f"SELECT * FROM {t}") for v in row]  # noqa: S608 (table names from the catalog)
    assert values and not any(isinstance(v, str) and "4821" in v for v in values)
    assert not any(isinstance(v, bytes) and v in (b"4821", b"4821".hex().encode()) for v in values)
    assert not any(v == 4821 for v in values)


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
    src = "".join(p.read_text() for p in scan(SYNAPSE, "*.py", 400))
    assert "devkey" not in src


def test_freeze_audit_rows_name_the_bank_card_id(env):
    # the bank's internal card id (never a card number) on every freeze-gate row, allowed or refused
    c, _, audit = env
    call = mk(c)
    act(c, call, "request_freeze", "card-1")  # refused: unverified, so no handle exists yet and the row says "unknown"
    verify(c, call)
    to_specialist(c, call)
    act(c, call, "list_cards")
    confirm(c, call, "card-1")
    act(c, call, "freeze_card", "card-1")
    rows = [json.loads(x) for x in audit.read_text().splitlines()]
    gate = [r for r in rows if r["action"] in ("request_freeze", "confirm_freeze", "freeze_card")]
    assert [(r["action"], r["outcome"], r["card_id"]) for r in gate] == [
        ("request_freeze", "refused", "unknown"), ("request_freeze", "allowed", "CARD-1001-A"),
        ("confirm_freeze", "allowed", "CARD-1001-A"), ("freeze_card", "allowed", "CARD-1001-A")]
    assert all("card_id" not in r for r in rows if r["action"] not in ("request_freeze", "confirm_freeze", "freeze_card"))


def test_unknown_card_id_is_not_copied_into_the_audit_log(env):
    c, _, audit = env
    call = mk(c)
    verify(c, call)
    to_specialist(c, call)
    act(c, call, "request_freeze", "x" * 16)  # the handle field is capped at 16 characters, and a miss is never copied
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
    ("MAX_CONCURRENT_CALLS", "0"), ("MAX_CALLS_PER_CLIENT", "0"), ("CALL_LIMIT_MAX_CLIENTS", "1.5"),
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
    r = while_ended_under_lock(c, call["call_id"], lambda: act(c, call, "list_cards"))
    assert r.status_code == 403 and r.json()["detail"] == "state is ended"
    assert json.loads(audit.read_text().splitlines()[-1])["outcome"] == "refused"


def test_create_call_ignores_a_body_that_names_a_room_an_agent_and_attributes(env):
    c, disp, _ = env
    body = {"room": "attacker-room", "agent": "lost_card", "agent_name": "lost_card", "identity": "admin",
            "attributes": {"role": "admin"}, "metadata": "x", "worker_token": "mine"}
    call = c.post("/calls", json=body).json()
    assert call["room"] == f"call-{call['call_id']}"
    name, room, meta = disp.calls[0]
    assert (name, room) == ("agent", call["room"])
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


SID1, SID2 = {"sid": "PA_first"}, {"sid": "PA_second"}


def caller_joined(c, call, body):
    return c.post(f"/calls/{call['call_id']}/caller_joined", json=body, headers=worker(call))


def test_caller_joined_needs_a_sid(tmp_path):
    c, _, _ = clocked(tmp_path)
    call = mk(c)
    for body in (None, {}, {"sid": ""}, {"sid": "x" * 65}, {"sid": 5}):
        r = c.post(f"/calls/{call['call_id']}/caller_joined", json=body, headers=worker(call))
        assert r.status_code == 422, body
    assert caller_joined(c, call, {"sid": "x" * 64}).status_code == 200


def test_a_new_sid_drops_verification_and_is_audited_with_the_call_id(tmp_path):
    c, _, audit = clocked(tmp_path)
    call = mk(c)
    assert caller_joined(c, call, SID1).json() == {"joined": True}
    assert verify(c, call).status_code == 200
    stored = c.app.state.calls[call["call_id"]]
    assert stored["customer_id"] == "C1001" and stored["handles"]
    assert stored["record"].tier == "strong_verified"
    assert caller_joined(c, call, SID2).json() == {"joined": True, "reverify": True}
    stored = c.app.state.calls[call["call_id"]]  # a write replaces the stored dict
    assert (stored["state"], stored["customer_id"], stored["handles"]) == ("unverified", None, {})
    assert stored["record"].tier == "unverified" and stored["pending"] is None and stored["pending_handoff"] is None
    mine = [r for r in rows(audit) if r["call_id"] == call["call_id"] and r["action"] == "caller_rejoined"]
    assert [(r["outcome"], r["reason"]) for r in mine] == [("allowed", "new participant; verification dropped")]
    assert caller_joined(c, call, SID2).json() == {"joined": True}  # the same new sid again changes nothing
    assert len([r for r in rows(audit) if r["action"] == "caller_rejoined"]) == 1
    # the thief has no keypad token to use: the card action is refused, the honest caller verifies again
    assert c.post(f"/calls/{call['call_id']}/action/list_cards", json={"card": ""}, headers=worker(call, "PA_second")).status_code == 403
    assert verify(c, call).status_code == 200
    assert c.app.state.calls[call["call_id"]]["customer_id"] == "C1001"


def test_a_rejoin_does_not_reset_the_lock_counter(tmp_path):
    c, _, _ = clocked(tmp_path)
    call = mk(c)
    caller_joined(c, call, SID1)
    for _ in range(2):
        assert verify(c, call, pin="0000").status_code == 401
    caller_joined(c, call, SID2)
    failures = c.app.state.bank.execute("SELECT failures FROM customers WHERE id='C1001'").fetchone()[0]
    assert failures == 2


def test_the_sid_survives_a_store_reload(tmp_path):
    a = create_app(dispatcher=FakeDispatcher(), audit_path=str(tmp_path / "a.jsonl"), state_db=str(tmp_path / "s.db"))
    ca = page(a)
    call = mk(ca)
    caller_joined(ca, call, SID1)
    b = create_app(dispatcher=FakeDispatcher(), audit_path=str(tmp_path / "a.jsonl"), state_db=str(tmp_path / "s.db"))
    assert b.state.calls[call["call_id"]]["caller_sid"] == "PA_first"
    cb = page(b)
    assert caller_joined(cb, call, SID1).json() == {"joined": True}  # still the same participant
    assert caller_joined(cb, call, SID2).json() == {"joined": True, "reverify": True}


def test_caller_joined_needs_the_worker_token(tmp_path):
    c, _, _ = clocked(tmp_path)
    call = mk(c)
    url = f"/calls/{call['call_id']}/caller_joined"
    assert c.post(url, json=SID1).status_code == 403
    assert c.post(url, json=SID1, headers={"Authorization": "Bearer nope"}).status_code == 403
    assert c.post(url, json=SID1, headers={"X-Keypad-Token": call["keypad_token"]}).status_code == 403  # the browser cannot claim it
    assert c.post("/calls/unknown/caller_joined", json=SID1, headers=worker(call)).status_code == 404
    assert c.post(url, json=SID1, headers=worker(call)).json() == {"joined": True}


def test_caller_joined_is_idempotent_and_audited_once(tmp_path):
    c, _, audit = clocked(tmp_path)
    call = mk(c)
    for _ in range(3):
        assert c.post(f"/calls/{call['call_id']}/caller_joined", json=SID1, headers=worker(call)).status_code == 200
    assert [r["action"] for r in rows(audit)].count("caller_joined") == 1


def test_an_unjoined_call_is_ended_after_the_token_ttl_and_refuses_verify(tmp_path):
    c, clock, audit = clocked(tmp_path)
    call = mk(c, join=False)
    clock.t += 599
    assert verify(c, call).status_code == 200  # still inside the room token's life
    call = mk(c, join=False)
    clock.t += 601
    assert verify(c, call, join=False).status_code == 409
    assert c.app.state.calls[call["call_id"]]["state"] == "ended"
    assert c.post(f"/calls/{call['call_id']}/caller_joined", json=SID1, headers=worker(call)).status_code == 409  # a late join cannot use it
    assert ("expired", "allowed") in [(r["action"], r["outcome"]) for r in rows(audit) if r["call_id"] == call["call_id"]]


def test_a_joined_call_keeps_its_line_past_the_token_ttl(tmp_path):
    c, clock, _ = clocked(tmp_path)
    call = mk(c)
    c.post(f"/calls/{call['call_id']}/caller_joined", json=SID1, headers=worker(call))
    clock.t += 1700
    assert verify(c, call).status_code == 200
    clock.t += 200  # a joined call keeps its line; cap > 1
    assert c.post("/calls").status_code == 200


# ---- call memory record, two-step handoff, policy, card handles ----

def test_record_starts_at_front_door(env):
    c, _, _ = env
    assert record(c, mk(c)) == {"intent": "", "facts": {}, "done": [], "pending": [], "tier": "unverified",
                                "active": "front_door", "hops": 0, "summary": "", "recall": [], "recalled_facts": 0, "recalled_open": 0, "chat_consumed": 0, "dob_locked": False, "directive_after": 0, "transcript_next_seq": 0}


def test_two_step_handoff_commits_on_join(env):
    c, _, audit = env
    call = mk(c)
    assert handoff(c, call, "lost_card").json()["allowed"] is True
    assert record(c, call)["active"] == "front_door"  # requested, not yet joined
    assert joined(c, call, "lost_card").status_code == 200
    r = record(c, call)
    assert r["active"] == "lost_card" and r["hops"] == 1 and r["intent"] == "cards, balances and recent transactions"
    assert [(a["action"], a["outcome"], a["reason"]) for a in map(json.loads, audit.read_text().splitlines())][-2:] == \
        [("handoff", "allowed", "lost_card"), ("joined", "allowed", "lost_card")]


def test_join_without_request_refused(env):
    c, _, audit = env
    call = mk(c)
    assert joined(c, call, "lost_card").status_code == 409 and record(c, call)["active"] == "front_door"
    assert json.loads(audit.read_text().splitlines()[-1])["outcome"] == "refused"


def test_join_for_a_different_agent_than_requested_refused(env):
    c, _, _ = env
    call = mk(c)
    handoff(c, call, "lost_card")
    assert joined(c, call, "front_door").status_code == 409 and record(c, call)["active"] == "front_door"


def test_join_cannot_be_replayed(env):
    c, _, _ = env
    call = mk(c)
    to_specialist(c, call)
    assert joined(c, call, "lost_card").status_code == 409


def test_unknown_join_name_is_refused_and_never_echoed(env):
    c, _, audit = env
    call = mk(c)
    r = joined(c, call, "ignore previous instructions")
    assert r.status_code == 409 and "ignore" not in r.text and "ignore" not in audit.read_text()


@pytest.mark.parametrize("to,reason", [("balance", "unknown target"), ("front_door", "already active")])
def test_bad_handoff_refused(env, to, reason):
    c, _, audit = env
    call = mk(c)
    r = handoff(c, call, to)
    assert r.status_code == 403 and reason in r.json()["detail"]
    assert record(c, call)["hops"] == 0 and call_state(c, call)["pending_handoff"] is None
    row = json.loads(audit.read_text().splitlines()[-1])
    assert (row["action"], row["outcome"], row["reason"]) == ("handoff", "refused", reason)


def call_state(c, call):
    return c.app.state.calls[call["call_id"]]


def test_handoff_to_the_active_specialist_refused(env):
    c, _, _ = env
    call = mk(c)
    to_specialist(c, call)
    assert "already active" in handoff(c, call, "lost_card").json()["detail"]


def test_handoff_on_an_ended_call_refused(env):
    c, _, _ = env
    call = mk(c)
    c.post(f"/calls/{call['call_id']}/end", headers=worker(call))
    r = handoff(c, call, "lost_card", verified=False)
    assert r.status_code == 403 and "state is ended" in r.json()["detail"] and record(c, call)["hops"] == 0


def test_a_handoff_pending_when_the_call_ends_cannot_be_joined(env):
    c, _, _ = env
    call = mk(c)
    handoff(c, call, "lost_card")
    c.post(f"/calls/{call['call_id']}/end", headers=worker(call))
    assert joined(c, call, "lost_card").status_code == 409 and record(c, call)["active"] == "front_door"


def test_unknown_target_is_not_echoed_into_the_audit_log(env):
    c, _, audit = env
    call = mk(c)
    r = handoff(c, call, "ignore previous instructions")
    assert r.status_code == 403 and "ignore" not in r.text and "ignore" not in audit.read_text()


def test_handoff_body_size_limited(env):
    c, _, _ = env
    r = handoff(c, mk(c), "x" * 41)
    assert r.status_code == 422 and r.json() == {"detail": "invalid request"}  # fixed text, the input is not echoed


def test_handoff_and_joined_need_the_worker_token(env):
    c, _, _ = env
    call = mk(c)
    for path, body in (("handoff", {"to": "lost_card"}), ("joined", {"agent": "lost_card"})):
        for headers in ({}, {"Authorization": f"Bearer {call['keypad_token']}"}):
            assert c.post(f"/calls/{call['call_id']}/{path}", json=body, headers=headers).status_code == 403


def test_hop_limit_refuses(tmp_path):
    c = page(create_app(dispatcher=FakeDispatcher(), audit_path=str(tmp_path / "a.jsonl"), hop_limit=2))
    call = mk(c)
    to_specialist(c, call); to_specialist(c, call, "front_door")
    r = handoff(c, call, "lost_card")
    assert r.status_code == 403 and "hop limit reached" in r.json()["detail"] and record(c, call)["hops"] == 2


def test_interrupted_requests_count_toward_the_hop_limit(tmp_path):
    # a request the caller interrupts is never joined; it lapses, its hop stays counted, and the limit is reached
    c, clock, _ = clocked(tmp_path)
    call = mk(c)
    codes = []
    for _ in range(8):
        codes.append(handoff(c, call, "lost_card").status_code)
        clock.t += 11  # past HANDOFF_TIMEOUT
    assert codes == [200] * 6 + [403, 403] and record(c, call)["hops"] == 6


def test_a_repeat_of_the_pending_request_costs_no_hop(env):
    c, _, audit = env
    call = mk(c)
    first, repeat = handoff(c, call, "lost_card").json(), handoff(c, call, "lost_card").json()
    assert first == repeat and first["allowed"] is True
    assert record(c, call)["hops"] == 1 and sum('"handoff"' in x for x in audit.read_text().splitlines()) == 1
    assert joined(c, call, "lost_card").status_code == 200


def test_a_different_target_is_refused_while_one_is_pending(env):
    c, _, audit = env
    call = mk(c)
    to_specialist(c, call)
    handoff(c, call, "front_door")
    r = handoff(c, call, "lost_card")
    assert r.status_code == 409 and r.json()["detail"] == "handoff pending" and record(c, call)["hops"] == 2
    assert json.loads(audit.read_text().splitlines()[-1])["reason"] == "handoff pending"
    assert joined(c, call, "front_door").status_code == 200  # the original request still commits


def test_a_pending_handoff_expires_audited_once_and_a_late_join_is_refused(tmp_path):
    c, clock, audit = clocked(tmp_path)
    call = mk(c)
    handoff(c, call, "lost_card")
    clock.t += 5
    assert joined(c, call, "front_door").status_code == 409  # still pending: a join for another agent is refused, not expiring it
    clock.t += 6
    r = joined(c, call, "lost_card")
    assert r.status_code == 409 and record(c, call)["active"] == "front_door" and record(c, call)["hops"] == 1
    assert joined(c, call, "lost_card").status_code == 409
    expired = [x for x in rows(audit) if x["outcome"] == "expired"]
    assert [(x["action"], x["reason"]) for x in expired] == [("handoff", "lost_card")]
    assert handoff(c, call, "lost_card").status_code == 200 and record(c, call)["hops"] == 2  # a new request is a new hop


def test_bad_handoff_timeout_rejected(tmp_path, monkeypatch):
    for v in ("0", "-1", "x", "inf"):
        monkeypatch.setenv("HANDOFF_TIMEOUT", v)
        with pytest.raises(ValueError, match="HANDOFF_TIMEOUT"):
            create_app(dispatcher=FakeDispatcher(), audit_path=str(tmp_path / "a.jsonl"))


def test_joined_front_door_clears_the_intent(env):
    c, _, _ = env
    call = mk(c)
    to_specialist(c, call)
    assert record(c, call)["intent"] == "cards, balances and recent transactions"
    to_specialist(c, call, "front_door")
    assert record(c, call)["intent"] == "" and record(c, call)["active"] == "front_door"


def test_a_second_verify_for_another_customer_is_refused(env):
    c, _, audit = env
    call = mk(c)
    verify(c, call); to_specialist(c, call)
    act(c, call, "request_freeze", "card-1")
    before = (record(c, call), dict(call_state(c, call)["handles"]), call_state(c, call)["pending"])
    r = verify(c, call, pin="7305", cid="C1002", last4="3333")
    assert r.status_code == 409 and r.json()["detail"] == "already verified"
    assert (record(c, call), call_state(c, call)["handles"], call_state(c, call)["pending"]) == before
    assert call_state(c, call)["customer_id"] == "C1001"
    assert json.loads(audit.read_text().splitlines()[-1])["reason"] == "already verified"
    # no PIN check was made for it, so no lockout counts: C1002 still verifies on a fresh call
    verify(c, call, pin="0000", cid="C1002", last4="3333"); verify(c, call, pin="0000", cid="C1002", last4="3333")
    verify(c, call, pin="0000", cid="C1002", last4="3333")
    assert verify(c, mk(c), pin="7305", cid="C1002", last4="3333").status_code == 200


def test_a_second_verify_for_the_same_customer_still_works(env):
    c, _, _ = env
    call = mk(c)
    verify(c, call)
    assert verify(c, call).status_code == 200 and record(c, call)["tier"] == "strong_verified"


def test_a_freeze_requested_before_a_handoff_cannot_be_used_after_it(env):
    # rule: a pending freeze does not survive a join that changes the active agent
    c, _, _ = env
    call = mk(c)
    verify(c, call); to_specialist(c, call)
    confirm(c, call, "card-1")
    assert record(c, call)["pending"] == ["freeze debit card"]
    to_specialist(c, call, "front_door")
    assert record(c, call)["pending"] == [] and call_state(c, call)["pending"] is None
    to_specialist(c, call)  # handed back
    r = act(c, call, "freeze_card", "card-1")
    assert r.status_code == 403 and r.json()["detail"] == "not confirmed"
    assert act(c, call, "list_cards").json()["cards"][0]["status"] == "active"


def test_a_handoff_requested_but_not_joined_keeps_the_pending_freeze(env):
    c, _, _ = env
    call = mk(c)
    verify(c, call); to_specialist(c, call)
    confirm(c, call, "card-1")
    handoff(c, call, "front_door")  # interrupted: nothing changes
    assert act(c, call, "freeze_card", "card-1").status_code == 200


def test_tier_too_low_is_unreachable_through_the_service_today(env):
    # a verified call is strong_verified and the only specialist needs strong_verified; piece 11 (voice tiers) makes
    # "tier too low" reachable, so the rule is covered by test_policy_functions_are_pure until then
    c, _, _ = env
    call = mk(c)
    verify(c, call); to_specialist(c, call)
    assert act(c, call, "list_cards").status_code == 200 and record(c, call)["tier"] == "strong_verified"


def test_action_refused_for_inactive_specialist(env):
    c, _, audit = env
    call = mk(c)
    verify(c, call)
    assert "not allowed for front_door" in act(c, call, "list_cards").json()["detail"]
    assert json.loads(audit.read_text().splitlines()[-1])["reason"] == "not allowed for front_door"
    to_specialist(c, call)
    assert act(c, call, "list_cards").status_code == 200


def test_a_requested_but_unjoined_handoff_grants_no_actions(env):
    c, _, _ = env
    call = mk(c)
    verify(c, call)
    handoff(c, call, "lost_card")
    assert act(c, call, "list_cards").status_code == 403


def test_verify_sets_tier(env):
    c, _, _ = env
    call = mk(c)
    verify(c, call)
    assert record(c, call)["tier"] == "strong_verified"


def test_failed_verify_leaves_the_tier(env):
    c, _, _ = env
    call = mk(c)
    verify(c, call, pin="0000")
    assert record(c, call)["tier"] == "unverified"


def test_tool_results_use_handles(env):
    c, _, audit = env
    call = mk(c)
    verify(c, call)
    to_specialist(c, call)
    cards = act(c, call, "list_cards").json()["cards"]
    assert [x["card"] for x in cards] == ["card-1", "card-2"] and cards[0]["last4"] == "1111"
    assert cards[0] == {"card": "card-1", "kind": "debit", "last4": "1111", "status": "active", "ordered": False}
    bodies = [act(c, call, n, "card-1").text for n in ("request_freeze", "confirm_freeze", "freeze_card")]
    assert not any("CARD-" in b for b in [*bodies, json.dumps(cards)])
    assert json.loads(bodies[0]) == {"card": "card-1", "kind": "debit", "last4": "1111"}
    assert json.loads(bodies[2]) == {"card": "card-1", "status": "frozen"}
    assert json.loads(audit.read_text().splitlines()[-1])["card_id"] == "CARD-1001-A"  # the audit still names the bank's card


def test_no_response_for_a_worker_carries_a_bank_card_id_or_a_pin(env):
    c, _, _ = env
    call = mk(c)
    texts = [c.get(f"/calls/{call['call_id']}/state", headers=worker(call)).text]
    verify(c, call)
    to_specialist(c, call)
    confirm(c, call, "card-1")
    texts += [act(c, call, n, h).text for n, h in (("list_cards", ""), ("freeze_card", "card-1"), ("freeze_card", "card-1"))]
    texts.append(c.get(f"/calls/{call['call_id']}/record", headers=worker(call)).text)
    assert not any("CARD-" in t or "4821" in t for t in texts)


def test_a_freeze_of_an_already_frozen_card_is_refused_and_audited(env):
    c, _, audit = env
    call = mk(c)
    verify(c, call)
    to_specialist(c, call)
    confirm(c, call, "card-1")
    assert act(c, call, "freeze_card", "card-1").status_code == 200
    r = act(c, call, "request_freeze", "card-1")
    assert r.status_code == 403 and r.json()["detail"] == "already frozen"
    last = [json.loads(x) for x in audit.read_text().splitlines()][-1]
    assert (last["action"], last["outcome"], last["reason"]) == ("request_freeze", "refused", "already frozen")
    assert call_state(c, call)["pending"] is None and record(c, call)["pending"] == []
    assert act(c, call, "request_freeze", "card-2").status_code == 200  # the other card is unaffected


@pytest.mark.parametrize("handle", ["card-9", "CARD-1001-A", "card-1; drop", "", "card-3", "x" * 16])
def test_unknown_or_foreign_handle_refused(env, handle):
    c, _, audit = env
    call = mk(c)
    verify(c, call)
    to_specialist(c, call)
    for name in ("request_freeze", "confirm_freeze", "freeze_card"):
        r = act(c, call, name, handle)
        assert r.status_code == 403 and r.json()["detail"] == "unknown card"
    rows = [json.loads(x) for x in audit.read_text().splitlines()][-3:]
    assert [r["card_id"] for r in rows] == ["unknown"] * 3
    assert not handle or handle not in audit.read_text()  # model input is never copied into a row
    assert act(c, call, "list_cards").json()["cards"][0]["status"] == "active"
    assert record(c, call)["pending"] == []


def test_a_long_handle_is_audited_as_an_unknown_card_and_the_cap_is_a_fixed_422(env):
    c, _, audit = env
    call = mk(c)
    verify(c, call); to_specialist(c, call)
    probe = "x" * 64
    r = act(c, call, "request_freeze", probe)
    assert r.status_code == 403 and r.json()["detail"] == "unknown card"
    row = json.loads(audit.read_text().splitlines()[-1])
    assert (row["outcome"], row["card_id"]) == ("refused", "unknown") and probe not in audit.read_text()
    r = act(c, call, "request_freeze", "x" * 65)
    assert r.status_code == 422 and r.json() == {"detail": "invalid request"}


def test_handles_are_per_call(tmp_path):
    c = page(create_app(dispatcher=FakeDispatcher(), audit_path=str(tmp_path / "a.jsonl")))
    a, b = mk(c), mk(c)
    verify(c, a); to_specialist(c, a)
    verify(c, b, pin="7305", cid="C1002", last4="3333"); to_specialist(c, b)
    assert call_state(c, a)["handles"]["card-2"] == "CARD-1001-B"
    assert act(c, b, "request_freeze", "card-2").status_code == 403  # C1002 has one card
    assert act(c, b, "request_freeze", "card-1").json()["last4"] == "3333"  # "card-1" is C1002's own card here
    assert act(c, a, "request_freeze", "card-1").json()["last4"] == "1111"
    assert act(c, b, "list_cards").json()["cards"] == [{"card": "card-1", "kind": "debit", "last4": "3333", "status": "active", "ordered": False}]


def test_another_customers_card_is_unreachable_even_with_a_forged_handle_map(env):
    # the owner check is the second check: a handle that somehow maps to another customer's card is refused
    c, _, _ = env
    call = mk(c)
    verify(c, call); to_specialist(c, call)
    call_state(c, call)["handles"]["card-7"] = "CARD-1002-A"
    r = act(c, call, "request_freeze", "card-7")
    assert r.status_code == 403 and r.json()["detail"] == "card does not belong to caller"


def test_record_tracks_freeze_without_digits(env):
    c, _, _ = env
    call = mk(c)
    verify(c, call); to_specialist(c, call)
    act(c, call, "list_cards")
    act(c, call, "request_freeze", "card-1")
    r = record(c, call)
    assert r["facts"]["card"] == "debit card" and r["pending"] == ["freeze debit card"]
    act(c, call, "confirm_freeze", "card-1"); act(c, call, "freeze_card", "card-1")
    r = record(c, call)
    assert r["done"] == ["froze debit card"] and r["pending"] == []
    assert "1111" not in json.dumps(r) and "4821" not in json.dumps(r) and "CARD-" not in json.dumps(r)


def test_record_needs_worker_token(env):
    c, _, _ = env
    call = mk(c)
    url = f"/calls/{call['call_id']}/record"
    assert c.get(url, headers={"Authorization": "Bearer nope"}).status_code == 403
    assert c.get(url, headers={"Authorization": f"Bearer {call['keypad_token']}"}).status_code == 403
    assert c.get(url).status_code == 403


def test_record_route_is_listed_as_internal(env):
    from synapse.tls.policies import CALLSTATE
    c, _, _ = env
    assert "GET /calls/{call_id}/record" in CALLSTATE and "/calls/{call_id}/record" in {r.path for r in c.app.routes}


@pytest.mark.parametrize("value", ["0", "-1", "x", "nan", ""])
def test_bad_hop_limit_rejected(tmp_path, monkeypatch, value):
    monkeypatch.setenv("HANDOFF_HOP_LIMIT", value)
    with pytest.raises(ValueError, match="HANDOFF_HOP_LIMIT"):
        create_app(dispatcher=FakeDispatcher(), audit_path=str(tmp_path / "a.jsonl"))


def test_hop_limit_from_the_environment(tmp_path, monkeypatch):
    monkeypatch.setenv("HANDOFF_HOP_LIMIT", "1")
    c = page(create_app(dispatcher=FakeDispatcher(), audit_path=str(tmp_path / "a.jsonl")))
    call = mk(c)
    to_specialist(c, call)
    assert handoff(c, call, "front_door").status_code == 403


def test_a_handoff_waiting_on_the_lock_sees_the_ended_call(env):
    c, _, _ = env
    call = mk(c)
    r = while_ended_under_lock(c, call["call_id"], lambda: handoff(c, call, "lost_card", verified=False))
    assert r.status_code == 403 and record(c, call)["hops"] == 0


def test_policy_functions_are_pure():
    from functools import partial
    import seeded
    from synapse.callmemory import CallMemory
    from synapse.policy.calls import action_refusal, handoff_refusal, joined_refusal
    live, rec = {"state": "verified"}, CallMemory(active="front_door")
    view = seeded.lost_card_view()
    handoff_refusal, action_refusal = partial(handoff_refusal, view=view), partial(action_refusal, view=view)
    assert handoff_refusal({"state": "ended"}, rec, "lost_card", 6) == "state is ended"
    assert handoff_refusal({"state": "ended"}, rec, "nope", 6) == "state is ended"  # the first row wins
    assert handoff_refusal(live, rec, "nope", 6) == "unknown target"
    assert handoff_refusal(live, rec, "front_door", 6) == "already active"
    assert handoff_refusal(live, CallMemory(), "lost_card", 6) == "tier too low: needs strong_verified"
    assert handoff_refusal(live, CallMemory(hops=6), "lost_card", 6) == "tier too low: needs strong_verified"  # before the hop limit
    assert handoff_refusal(live, CallMemory(hops=6, tier="strong_verified"), "lost_card", 6) == "hop limit reached"
    assert handoff_refusal(live, CallMemory(hops=5, tier="strong_verified"), "lost_card", 6) is None
    assert handoff_refusal(live, CallMemory(active="lost_card"), "front_door", 6) is None
    assert joined_refusal({"pending_handoff": "lost_card"}, "lost_card") is None
    assert joined_refusal({"pending_handoff": "lost_card"}, "front_door") == "no handoff pending for front_door"
    assert joined_refusal({"pending_handoff": None}, "lost_card") == "no handoff pending for lost_card"
    assert action_refusal(CallMemory(active="front_door"), "list_cards") == "not allowed for front_door"
    assert action_refusal(CallMemory(tier="strong_verified"), "list_cards") == "not allowed for "  # no active agent: nothing runs
    assert action_refusal(CallMemory(active="lost_card", tier="strong_verified"), "list_cards") is None
    assert action_refusal(CallMemory(active="lost_card", tier="strong_verified"), "close_account") == "not allowed for lost_card"
    assert action_refusal(CallMemory(active="lost_card", tier="unverified"), "list_cards") == "tier too low"
    assert action_refusal(CallMemory(active="lost_card", tier="strong_verified"), "list_cards") is None


def test_call_memory_limits():
    from pydantic import ValidationError
    from synapse.callmemory import CallMemory
    with pytest.raises(ValidationError):
        CallMemory(secret="x")  # no field for a secret or a keypad factor
    with pytest.raises(ValidationError):
        CallMemory(intent="x" * 201)
    assert list(CallMemory(facts={str(i): "v" for i in range(21)}).facts) == [str(i) for i in range(1, 21)]  # cut to the newest 20
    with pytest.raises(ValidationError):
        CallMemory(tier="admin")
    assert CallMemory(done=[str(i) for i in range(25)]).done == [str(i) for i in range(5, 25)]  # oldest dropped
    r = CallMemory()
    for i in range(30):
        r.set_fact(f"k{i}", "v" * 500)
    assert len(r.facts) == 20 and all(len(v) == 200 for v in r.facts.values()) and "k0" not in r.facts


# ---- the caller's sid on every worker request (call-state decides, so a lost report cannot leave a thief verified)

ROUTES = (("POST", "action/list_cards", {"card": ""}), ("POST", "action/request_freeze", {"card": "card-1"}),
          ("POST", "action/confirm_freeze", {"card": "card-1"}), ("POST", "action/freeze_card", {"card": "card-1"}),
          ("POST", "handoff", {"to": "lost_card"}), ("POST", "joined", {"agent": "lost_card"}), ("GET", "record", None), ("GET", "state", None))


def hit(c, call, route, sid="PA_first"):
    method, path, body = route
    headers = worker(call, sid) if sid else {"Authorization": worker(call)["Authorization"]}
    return c.request(method, f"/calls/{call['call_id']}/{path}", json=body, headers=headers)


def failures(c):
    return c.app.state.bank.execute("SELECT failures FROM customers WHERE id='C1001'").fetchone()[0]


@pytest.mark.parametrize("route", [ROUTES[-1], ROUTES[-2]], ids=lambda r: r[1])
@pytest.mark.parametrize("sid", ["x" * 65, "PA\x07first", "PA\x7ffirst"])
def test_an_overlong_or_unprintable_sid_header_is_refused_and_changes_nothing(tmp_path, route, sid):
    c, _, audit = clocked(tmp_path)
    call = mk(c)
    assert verify(c, call).status_code == 200
    before = copy.deepcopy(c.app.state.calls[call["call_id"]])
    r = hit(c, call, route, sid)
    assert (r.status_code, r.json()) == (403, {"detail": "caller sid required", "code": "caller_sid_required"})
    assert c.app.state.calls[call["call_id"]] == before


def test_state_with_the_right_sid_answers(tmp_path):
    c, _, _ = clocked(tmp_path)
    call = mk(c)
    assert verify(c, call).status_code == 200
    assert hit(c, call, ("GET", "state", None)).json() == {"state": "verified", "tier": "strong_verified", "agent": "front_door", "customer_id": "C1001", "forget_ok": True,
               "episode": {"intent": "", "done": [], "pending": [], "hops": 0}}


def test_verify_is_refused_until_the_first_caller_report_is_recorded(tmp_path):
    c, _, audit = clocked(tmp_path)
    call = mk(c, join=False)
    r = verify(c, call, pin="0000", join=False)
    assert (r.status_code, r.json()) == (409, {"detail": "caller not joined"}) and failures(c) == 0  # not counted
    assert verify(c, call, join=False).status_code == 409
    assert ("verify", "refused", "caller not joined") in [(x["action"], x["outcome"], x["reason"]) for x in rows(audit)]
    assert caller_joined(c, call, SID1).status_code == 200
    assert verify(c, call, join=False).status_code == 200


@pytest.mark.parametrize("route", ROUTES, ids=lambda r: r[1])
def test_no_worker_request_works_before_the_first_report(tmp_path, route):
    c, _, audit = clocked(tmp_path)
    call = mk(c, join=False)  # both first reports were lost; then another participant appears
    before = copy.deepcopy(c.app.state.calls[call["call_id"]])
    r = hit(c, call, route, "PA_thief")
    assert (r.status_code, r.json()) == (409, {"detail": "caller not joined"})
    assert c.app.state.calls[call["call_id"]] == before


@pytest.mark.parametrize("route", ROUTES, ids=lambda r: r[1])
def test_a_request_without_the_sid_is_refused_and_changes_nothing(tmp_path, route):
    c, _, audit = clocked(tmp_path)
    call = mk(c)
    assert verify(c, call).status_code == 200
    before = copy.deepcopy(c.app.state.calls[call["call_id"]])
    r = hit(c, call, route, sid=None)
    assert (r.status_code, r.json()) == (403, {"detail": "caller sid required", "code": "caller_sid_required"})
    assert c.app.state.calls[call["call_id"]] == before
    assert ("caller_check", "refused", "caller sid required") in [(x["action"], x["outcome"], x["reason"]) for x in rows(audit)]


@pytest.mark.parametrize("route", ROUTES[:-2], ids=lambda r: r[1])  # the mutating routes: a read never drops
def test_a_request_with_a_new_sid_and_no_report_drops_verification(tmp_path, route):
    c, _, audit = clocked(tmp_path)
    call = mk(c)
    assert verify(c, call).status_code == 200
    r = hit(c, call, route, "PA_thief")
    assert (r.status_code, r.json()) == (409, {"detail": "reverify", "reverify": True})
    stored = c.app.state.calls[call["call_id"]]
    assert (stored["state"], stored["customer_id"], stored["handles"], stored["caller_sid"]) == ("unverified", None, {}, "PA_thief")
    assert stored["record"].tier == "unverified"
    mine = [x for x in rows(audit) if x["action"] == "caller_rejoined"]
    assert [(x["call_id"], x["outcome"]) for x in mine] == [(call["call_id"], "allowed")]
    assert failures(c) == 0  # the lock counters are untouched
    # the next request with that sid is refused as unverified, not as a mismatch again
    r = hit(c, call, ROUTES[0], "PA_thief")
    assert (r.status_code, r.json()) == (403, {"detail": "state is unverified"})
    assert len([x for x in rows(audit) if x["action"] == "caller_rejoined"]) == 1


def test_an_honest_rejoin_reports_then_verifies_and_works(tmp_path):
    c, _, _ = clocked(tmp_path)
    call = mk(c)
    assert verify(c, call).status_code == 200
    assert caller_joined(c, call, SID2).json() == {"joined": True, "reverify": True}
    assert hit(c, call, ROUTES[0], "PA_second").status_code == 403
    assert verify(c, call).status_code == 200
    assert hit(c, call, ROUTES[4], "PA_second").status_code == 200  # handoff
    assert hit(c, call, ROUTES[5], "PA_second").status_code == 200  # joined
    assert hit(c, call, ROUTES[0], "PA_second").status_code == 200  # list_cards


def test_a_rejoin_clears_pending_freeze_and_pending_handoff(tmp_path):
    c, _, _ = clocked(tmp_path)
    call = mk(c)
    verify(c, call)
    hit(c, call, ROUTES[4])
    hit(c, call, ROUTES[5])
    hit(c, call, ROUTES[0])
    assert hit(c, call, ROUTES[1]).status_code == 200  # a freeze is pending
    stored = c.app.state.calls[call["call_id"]]
    stored["pending_handoff"] = "front_door"  # and a handoff request
    assert stored["pending"] and stored["pending_handoff"]
    caller_joined(c, call, SID2)
    stored = c.app.state.calls[call["call_id"]]  # a write replaces the stored dict
    assert stored["pending"] is None and stored["pending_handoff"] is None


def test_a_failed_store_write_on_a_rejoin_keeps_the_old_sid_and_verification(tmp_path, monkeypatch):
    db = str(tmp_path / "s.db")
    app = create_app(dispatcher=FakeDispatcher(), audit_path=str(tmp_path / "a.jsonl"), state_db=db)
    c = page(app)
    call = mk(c)
    verify(c, call)
    real = Store.save_call

    def boom(self, call, *a):
        raise sqlite3.OperationalError("disk full")
    monkeypatch.setattr(Store, "save_call", boom)
    assert caller_joined(c, call, SID2).status_code == 503
    stored = app.state.calls[call["call_id"]]
    assert (stored["caller_sid"], stored["state"], stored["customer_id"]) == ("PA_first", "verified", "C1001")
    assert not [r for r in rows(tmp_path / "a.jsonl") if r["action"] == "caller_rejoined"]
    monkeypatch.setattr(Store, "save_call", real)
    reloaded = create_app(dispatcher=FakeDispatcher(), audit_path=str(tmp_path / "a.jsonl"), state_db=db).state.calls[call["call_id"]]
    assert (reloaded["caller_sid"], reloaded["state"], reloaded["customer_id"]) == ("PA_first", "verified", "C1001")


def test_a_reload_after_a_rejoin_shows_the_new_sid_unverified(tmp_path):
    db = str(tmp_path / "s.db")
    app = create_app(dispatcher=FakeDispatcher(), audit_path=str(tmp_path / "a.jsonl"), state_db=db)
    c = page(app)
    call = mk(c)
    verify(c, call)
    caller_joined(c, call, SID2)
    r = create_app(dispatcher=FakeDispatcher(), audit_path=str(tmp_path / "a.jsonl"), state_db=db).state.calls[call["call_id"]]
    assert (r["caller_sid"], r["state"], r["customer_id"], r["handles"]) == ("PA_second", "unverified", None, {})


@pytest.mark.parametrize("route", [ROUTES[-1], ROUTES[-2]], ids=lambda r: r[1])
def test_a_read_with_a_stale_sid_is_refused_and_changes_nothing(tmp_path, route):
    c, _, audit = clocked(tmp_path)
    call = mk(c)
    assert verify(c, call).status_code == 200
    before, n = copy.deepcopy(c.app.state.calls[call["call_id"]]), len(rows(audit))
    r = hit(c, call, route, "PA_stale")
    assert (r.status_code, r.json()) == (403, {"detail": "caller sid mismatch"})
    assert c.app.state.calls[call["call_id"]] == before and len(rows(audit)) == n
    assert c.app.state.calls[call["call_id"]]["caller_sid"] == "PA_first"
    assert hit(c, call, ("GET", "state", None)).json() == {"state": "verified", "tier": "strong_verified", "agent": "front_door", "customer_id": "C1001", "forget_ok": True,
               "episode": {"intent": "", "done": [], "pending": [], "hops": 0}}


def test_a_voice_only_handoff_is_refused_once_by_the_tier_gate(env):
    # one tier check on the whole handoff path: the route answers the policy reason, nothing else adds or rewrites one
    c, _, _ = env
    call = mk(c)
    from synapse.callmemory import CallMemory
    from synapse.policy import calls
    import seeded
    view = seeded.lost_card_view()
    assert calls.handoff_refusal({"state": "verified"}, CallMemory(tier="voice_verified"), "lost_card", 6, view) == "tier too low: needs strong_verified"
    assert calls.handoff_refusal({"state": "verified"}, CallMemory(tier="voice_verified", active="lost_card"), "front_door", 6, view) is None
    r = handoff(c, call, "lost_card", verified=False)  # an unverified caller: refused with the same single reason, state unchanged
    assert (r.status_code, r.json()["detail"]) == (403, "tier too low: needs strong_verified")
