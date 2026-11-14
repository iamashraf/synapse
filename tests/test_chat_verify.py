"""Chat verification in call-state: DOB then a one-time code, and the demo phone route."""
import hmac
import json
import logging

import pytest

from synapse.callstate import app as appmod
from synapse.callstate.app import MAX_DOB_FAILURES, _dob_hash
from synapse.demo_secrets import DEMO_DOBS
from test_voice_callstate import PEPPER, WRONG_DOB, Clock, audit, make_env, new_call, record, second_call

DOB = DEMO_DOBS["C1001"].isoformat()
START, CODE = "call.chat_verify_start", "call.chat_verify_code"


@pytest.fixture
def env(tmp_path):
    return make_env(tmp_path, clock=Clock())


def start(e, cid="C1001", dob=DOB):
    return e.c.post(f"/calls/{e.id}/chat/verify/start", json={"customer_id": cid, "dob": dob}, headers=e.auth)


def code(e, c):
    return e.c.post(f"/calls/{e.id}/chat/verify/code", json={"code": c}, headers=e.auth)


def sent(e):
    return e.app.state.otp_outbox[e.id]  # the demo "phone": the only place the plain code lives


def wrong_for(e):
    return "000000" if sent(e) != "000000" else "000001"


def test_dob_alone_leaves_tier_unverified(env):
    assert start(env).json() == {"sent": True}
    assert record(env)["tier"] == "unverified"


def test_right_dob_and_code_is_strong_verified(env):
    start(env)
    assert code(env, sent(env)).json() == {"verified": True}
    rec = record(env)
    assert rec["tier"] == "strong_verified" and env.app.state.calls[env.id]["customer_id"] == "C1001"
    acts = [(r["action"], r["outcome"]) for r in audit(env)]
    assert ("chat_verify_start", "allowed") in acts and ("otp_issued", "allowed") in acts and ("otp_verify", "allowed") in acts


def test_wrong_dob_three_per_call_then_refused_uniformly(env):
    assert [start(env, dob=WRONG_DOB).json() for _ in range(MAX_DOB_FAILURES)] == \
        [{"verified": False, "attempts_left": n} for n in (2, 1, 0)]
    assert start(env).json() == {"verified": False, "attempts_left": 0}  # right date, call exhausted: no code
    assert env.id not in env.app.state.otp_outbox


def test_five_wrong_per_customer_lock_shared_with_dob_route(tmp_path):
    e = make_env(tmp_path)
    for _ in range(2):
        start(e, dob=WRONG_DOB)
        e = second_call(e)
    for _ in range(3):
        start(e, dob=WRONG_DOB)
    assert e.app.state.bank.execute("SELECT dob_locked_at FROM customers WHERE id='C1001'").fetchone()[0]
    e = second_call(e)
    assert start(e).json() == {"verified": False, "attempts_left": 2}  # locked: same shape as a wrong date, no code
    assert e.id not in e.app.state.otp_outbox


def test_unknown_customer_answers_like_a_wrong_date(env):
    assert start(env, cid="C9999").json() == {"verified": False, "attempts_left": 2}


def test_otp_expires(tmp_path):
    clk = Clock()
    e = make_env(tmp_path, clock=clk)
    start(e)
    c = sent(e)
    clk.t += 301
    assert code(e, c).json() == {"verified": False, "attempts_left": 0}
    assert record(e)["tier"] == "unverified"


def test_otp_dies_after_three_wrong(env):
    start(env)
    c = sent(env)
    assert [code(env, wrong_for(env)).json() for _ in range(3)] == [{"verified": False, "attempts_left": n} for n in (2, 1, 0)]
    assert code(env, c).json() == {"verified": False, "attempts_left": 0}
    assert record(env)["tier"] == "unverified"


def test_reissue_invalidates_old_and_caps_at_three(env):
    start(env)
    old = sent(env)
    start(env)
    new = sent(env)
    if new != old:
        assert code(env, old).json()["verified"] is False
    start(env)
    assert start(env).json() == {"verified": False, "attempts_left": 3}  # fourth issue refused
    assert code(env, sent(env)).json() == {"verified": True}


def test_only_a_hash_is_stored_and_nothing_leaks(env):
    start(env)
    c = sent(env)
    code(env, wrong_for(env))
    code(env, c)
    row = env.app.state.bank.execute("SELECT code_hash FROM otp").fetchone()[0]
    assert c.encode() not in row and row == hmac.new(PEPPER.encode(), f"{env.id}:C1001:{c}".encode(), "sha256").digest()
    raw = env.audit_path.read_text()
    assert c not in raw and DOB not in raw
    assert c not in json.dumps(env.c.get(f"/calls/{env.id}/record", headers=env.auth).json())


def test_code_is_bound_to_its_call(env):
    start(env)
    c = sent(env)
    other = second_call(env)
    assert code(other, c).json() == {"verified": False, "attempts_left": 0}


def test_rejoin_drops_the_pending_flow(env):
    start(env)
    c = sent(env)
    env.auth["X-Caller-Sid"] = "PA_other"
    assert code(env, c).status_code == 409
    assert record(env)["tier"] == "unverified"


def test_contact_column_seeded_and_migration_idempotent(env):
    bank = env.app.state.bank
    assert bank.execute("SELECT contact FROM customers WHERE id='C1001'").fetchone()[0].startswith("+44 7700 900")
    appmod._migrate(bank, PEPPER)
    appmod._migrate(bank, PEPPER)


def staff_get(e, path, token="tok"):
    return e.c.get(path, headers={"X-Staff-Token": token})


@pytest.fixture
def phone_env(tmp_path, monkeypatch):
    f = tmp_path / "staff_token"
    f.write_text("tok" * 12)
    f.chmod(0o600)
    monkeypatch.setenv("STAFF_TOKEN_FILE", str(f))
    monkeypatch.setenv("SYNAPSE_SIMULATOR", "1")
    return make_env(tmp_path, clock=Clock(), name="sim")


def test_phone_route_serves_the_code_to_staff_only(phone_env):
    e = phone_env
    start(e)
    url = f"/staff/simulator/phone/{e.id}"
    assert staff_get(e, url, "tok" * 12).json() == {"code": sent(e), "contact": "+44 7700 900101"}
    assert staff_get(e, url, "wrong").status_code in (401, 403)
    assert e.c.get(url, headers=e.auth).status_code in (401, 403)  # the worker/caller token is no key to the phone
    assert sent(e) not in e.audit_path.read_text()


def test_phone_route_is_absent_with_the_flag_off(env, monkeypatch):
    start(env)
    assert staff_get(env, f"/staff/simulator/phone/{env.id}").status_code in (404, 405)


def test_no_code_or_date_in_any_log_or_audit_line(env, caplog):
    caplog.set_level(logging.DEBUG)
    start(env, dob=WRONG_DOB)
    start(env)
    c = sent(env)
    code(env, wrong_for(env))
    code(env, c)
    seen = caplog.text + env.audit_path.read_text() + json.dumps(env.c.get(f"/calls/{env.id}/record", headers=env.auth).json())
    assert c not in seen and DOB not in seen and WRONG_DOB not in seen
    assert "registered contact" in caplog.text and "+44 7700 900101" not in caplog.text
