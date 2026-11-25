"""The caller page's chat verification and demo phone: /calls/{id}/caller/... on the call's keypad token. Same logic as the worker's
routes (the shared function), scoped to the caller's own call; the worker routes and their gates are unchanged."""
import json
import logging

import pytest
from test_chat_verify import DOB, WRONG_DOB, Clock, make_env

W_START, W_CODE = "/calls/{}/chat/verify/start", "/calls/{}/chat/verify/code"
C_START, C_CODE, C_PHONE = "/calls/{}/caller/chat/verify/start", "/calls/{}/caller/chat/verify/code", "/calls/{}/caller/demo-phone"
STAFF = "tok" * 12


def chat_call(e, channel="chat"):
    j = e.c.post("/calls", json={"channel": channel}).json()
    return j["call_id"], {"X-Keypad-Token": j["keypad_token"]}, {"Authorization": f"Bearer {e.app.state.calls[j['call_id']]['worker_token']}"}


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("SYNAPSE_CHAT_VERIFY", "1")
    monkeypatch.setenv("OTP_SENDER", "demo_phone")
    monkeypatch.setenv("SYNAPSE_SIMULATOR", "1")
    f = tmp_path / "staff_token"
    f.write_text(STAFF)
    f.chmod(0o600)
    monkeypatch.setenv("STAFF_TOKEN_FILE", str(f))
    e = make_env(tmp_path, clock=Clock())
    e.id, e.keypad_h, e.worker_h = chat_call(e)
    return e


def post(e, path, body, headers=None, call_id=None):
    return e.c.post(path.format(call_id or e.id), json=body, headers=e.keypad_h if headers is None else headers)


def start(e, **kw):
    return post(e, C_START, {"customer_id": "C1001", "dob": DOB}, **kw)


def test_the_caller_verifies_by_chat_start_then_code(env):
    assert start(env).json() == {"sent": True}
    code = env.app.state.otp_outbox[env.id]
    assert post(env, C_CODE, {"code": code}).json() == {"verified": True}
    assert env.app.state.calls[env.id]["customer_id"] == "C1001"
    assert env.c.get(f"/calls/{env.id}/record", headers=env.worker_h).json()["tier"] == "strong_verified"


def test_it_is_the_workers_logic_wrong_date_and_wrong_code_answer_as_the_worker_route(env):
    assert post(env, C_START, {"customer_id": "C1001", "dob": WRONG_DOB}).json() == {"verified": False, "attempts_left": 2}
    assert start(env).json() == {"sent": True}
    assert post(env, C_CODE, {"code": "000000" if env.app.state.otp_outbox[env.id] != "000000" else "000001"}).json() == {"verified": False, "attempts_left": 2}


def test_a_caller_token_of_another_call_changes_nothing(env):
    other, other_h, _ = chat_call(env)
    r = post(env, C_START, {"customer_id": "C1001", "dob": DOB}, headers=other_h)
    assert r.status_code == 403
    assert env.id not in env.app.state.otp_outbox and other not in env.app.state.otp_outbox
    start(env)
    assert post(env, C_CODE, {"code": env.app.state.otp_outbox[env.id]}, headers=other_h).status_code == 403
    assert env.app.state.calls[env.id]["customer_id"] is None
    assert env.c.get(C_PHONE.format(env.id), headers=other_h).status_code == 403


@pytest.mark.parametrize("headers", [{}, {"X-Keypad-Token": "nope"}, "worker"])
def test_no_token_a_wrong_token_or_the_workers_token_is_refused(env, headers):
    h = env.worker_h if headers == "worker" else headers
    assert post(env, C_START, {"customer_id": "C1001", "dob": DOB}, headers=h).status_code == 403
    assert post(env, C_CODE, {"code": "123456"}, headers=h).status_code == 403
    assert env.c.get(C_PHONE.format(env.id), headers=h).status_code == 403


def test_the_worker_routes_stay_the_workers_the_keypad_token_does_not_open_them(env):
    assert post(env, W_START, {"customer_id": "C1001", "dob": DOB}).status_code == 403
    assert post(env, W_CODE, {"code": "123456"}).status_code == 403
    assert env.id not in env.app.state.otp_outbox
    assert post(env, W_START, {"customer_id": "C1001", "dob": DOB}, headers=env.worker_h).json() == {"sent": True}  # unchanged for the worker


def test_the_workers_token_does_not_work_on_the_caller_route_even_with_a_sid(env):
    assert post(env, C_START, {"customer_id": "C1001", "dob": DOB}, headers={**env.worker_h, "X-Caller-Sid": "x"}).status_code == 403


def test_only_a_pure_chat_call_may_use_it(env):
    voice, h, w = chat_call(env, "voice")
    assert post(env, C_START, {"customer_id": "C1001", "dob": DOB}, headers=h, call_id=voice).status_code == 409
    assert voice not in env.app.state.otp_outbox
    # a voice call whose participant has joined: the page has no sid to give, so it cannot verify, and nothing is dropped or sent
    env.c.post(f"/calls/{voice}/caller_joined", json={"sid": "PA_x"}, headers={**w, 'X-Caller-Sid': 'PA_x'})
    assert post(env, C_START, {"customer_id": "C1001", "dob": DOB}, headers=h, call_id=voice).status_code == 403
    assert voice not in env.app.state.otp_outbox


def test_an_ended_call_is_refused(env):
    assert env.c.post(f"/calls/{env.id}/end", headers=env.keypad_h).status_code == 200
    assert start(env).status_code in (403, 409) and env.id not in env.app.state.otp_outbox


@pytest.mark.parametrize("body", [{}, {"customer_id": "C1001"}, {"customer_id": "x", "dob": DOB}, {"customer_id": "C1001", "dob": "02/04/1990"},
                                  {"customer_id": "C1001", "dob": DOB, "extra": 1}, [], "C1001"])
def test_start_input_is_strict_and_never_echoed(env, body):
    r = post(env, C_START, body)
    assert r.status_code == 422 and "C1001" not in r.text and DOB not in r.text and env.id not in env.app.state.otp_outbox


@pytest.mark.parametrize("body", [{}, {"code": "12345"}, {"code": "1234567"}, {"code": "12345a"}, {"code": 123456}, {"code": "123456", "x": 1}])
def test_code_input_is_strict_and_never_echoed(env, body):
    start(env)
    r = post(env, C_CODE, body)
    assert r.status_code == 422 and "12345" not in r.text


def test_each_route_has_a_per_call_rate_limit(env):
    seen = [post(env, C_CODE, {"code": "123456"}).status_code for _ in range(12)]
    assert seen[-1] == 429 and 429 not in seen[:10]
    other, h, _ = chat_call(env)
    assert post(env, C_CODE, {"code": "123456"}, headers=h, call_id=other).status_code == 200  # another call has its own window


def test_no_code_date_or_number_in_a_log_or_audit_line(env, caplog):
    caplog.set_level(logging.DEBUG)
    post(env, C_START, {"customer_id": "C1001", "dob": WRONG_DOB})
    start(env)
    c = env.app.state.otp_outbox[env.id]
    post(env, C_CODE, {"code": "000000" if c != "000000" else "000001"})
    post(env, C_CODE, {"code": c})
    env.c.get(C_PHONE.format(env.id), headers=env.keypad_h)
    seen = caplog.text + env.audit_path.read_text()
    assert c not in seen and DOB not in seen and WRONG_DOB not in seen and "+44 7700 900101" not in seen


def test_demo_phone_gives_the_callers_own_code_and_only_two_characters_of_the_contact(env):
    assert env.c.get(C_PHONE.format(env.id), headers=env.keypad_h).status_code == 404  # nothing sent yet
    start(env)
    r = env.c.get(C_PHONE.format(env.id), headers=env.keypad_h)
    assert r.json() == {"code": env.app.state.otp_outbox[env.id], "contact_last2": "01"}
    assert "7700" not in r.text


def test_demo_phone_has_a_rate_limit(env):
    start(env)
    seen = [env.c.get(C_PHONE.format(env.id), headers=env.keypad_h).status_code for _ in range(32)]
    assert seen[-1] == 429 and seen[0] == 200


def test_the_routes_are_absent_without_their_flags(tmp_path, monkeypatch):
    monkeypatch.delenv("SYNAPSE_CHAT_VERIFY", raising=False)
    monkeypatch.delenv("SYNAPSE_SIMULATOR", raising=False)
    e = make_env(tmp_path, clock=Clock())
    cid, h, _ = chat_call(e)
    assert post(e, C_START, {"customer_id": "C1001", "dob": DOB}, headers=h, call_id=cid).status_code in (404, 405)
    assert post(e, C_CODE, {"code": "123456"}, headers=h, call_id=cid).status_code in (404, 405)
    assert e.c.get(C_PHONE.format(cid), headers=h).status_code in (404, 405)
