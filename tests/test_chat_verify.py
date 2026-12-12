"""Chat verification in call-state: DOB then a one-time code, and the demo phone route."""
import hmac
import json
import logging

import pytest

from synapse.callstate import app as appmod, demo_seed
from synapse.callstate.app import MAX_DOB_FAILURES, _dob_hash
from synapse.demo_secrets import DEMO_DOBS
from test_voice_callstate import PEPPER, WRONG_DOB, Clock, audit, make_env, new_call, record, second_call

DOB = DEMO_DOBS["C1001"].isoformat()
START, CODE = "call.chat_verify_start", "call.chat_verify_code"


@pytest.fixture(autouse=True)
def demo_sender(monkeypatch):
    """The worker route exists with SYNAPSE_CHAT_VERIFY off too; without a sender it answers unavailable (test_otp_sender)."""
    monkeypatch.setenv("OTP_SENDER", "demo_phone")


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


def _five_misses_then_right(tmp_path, cid):
    """Five wrong dates for one id across three calls (2, 2, 1), then a fourth call with the right date."""
    e = make_env(tmp_path)
    out = []
    for n in (2, 2, 1):
        out += [start(e, cid=cid, dob=WRONG_DOB).json() for _ in range(n)]
        e = second_call(e)
    out.append(start(e, cid=cid).json())
    return e, out


def test_lock_moment_answers_like_an_unknown_id(tmp_path):
    """The 5th miss in a day locks a known id silently: the caller sees the unknown id's sequence, at the lock and after."""
    (tmp_path / "a").mkdir(); (tmp_path / "b").mkdir()
    known_env, known = _five_misses_then_right(tmp_path / "a", "C1001")
    assert known_env.app.state.bank.execute("SELECT dob_locked_at FROM customers WHERE id='C1001'").fetchone()[0]
    assert known_env.id not in known_env.app.state.otp_outbox  # locked: the right date sends no code
    _, unknown = _five_misses_then_right(tmp_path / "b", "C9999")  # read known_env first: on Postgres this world takes over the store
    assert known == unknown == [{"verified": False, "attempts_left": n} for n in (2, 1, 2, 1, 2, 2)]


def test_unknown_typed_id_is_not_stored(tmp_path):
    """dob_failure_log keeps a known id only: a typed unknown id still counts per call, with no id."""
    e = make_env(tmp_path)
    start(e, cid="C9999", dob=WRONG_DOB)
    start(e, cid="C1001", dob=WRONG_DOB)
    assert e.app.state.bank.execute("SELECT customer_id FROM dob_failure_log ORDER BY at").fetchall() == [(None,), ("C1001",)]
    assert start(e, cid="C9999", dob=WRONG_DOB).json() == {"verified": False, "attempts_left": 0}


def test_a_wrong_date_records_a_known_id_on_the_call_only(tmp_path):
    """The separation of duties binds a chat call that missed a known customer's date (fix round 3); an unknown id leaves nothing."""
    e = make_env(tmp_path)
    start(e, cid="C9999", dob=WRONG_DOB)
    start(e, cid="C1001", dob=WRONG_DOB)
    assert e.app.state.bank.execute("SELECT call_id, customer_id FROM call_tries").fetchall() == [(e.id, "C1001")]


def test_otp_expires(tmp_path):
    clk = Clock()
    e = make_env(tmp_path, clock=clk, wall_clock=clk)
    start(e)
    c = sent(e)
    clk.t += 301
    assert code(e, c).json() == {"verified": False, "attempts_left": 0}
    assert record(e)["tier"] == "unverified"


def test_otp_expiry_is_stored_on_the_wall_clock(tmp_path):
    mono, wall = Clock(), Clock()
    wall.t = 1.7e9  # the monotonic clock restarts near 0 with the process; the stored expiry must not
    e = make_env(tmp_path, clock=mono, wall_clock=wall)
    start(e)
    assert e.app.state.bank.execute("SELECT expires_at FROM otp").fetchone()[0] == wall.t + appmod.OTP_TTL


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
    clock = Clock()
    e = make_env(tmp_path, clock=clock, wall_clock=clock, name="sim")
    e.clock = clock
    return e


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


# ---- the demo phone: a dead code is not readable, and no state gives a 500 ----

PHONE = "tok" * 12


def phone(e, call_id=None):
    return staff_get(e, f"/staff/simulator/phone/{call_id or e.id}", PHONE)


def test_a_live_code_is_readable_and_every_dead_code_is_cleared(phone_env):
    e = phone_env
    start(e)
    live = sent(e)
    assert phone(e).json() == {"code": live, "contact": "+44 7700 900101"}
    # replaced: the second start's code is the only one on the phone
    start(e)
    assert phone(e).json()["code"] == sent(e)
    # used up by three wrong codes
    for _ in range(3):
        code(e, wrong_for(e))
    assert e.id not in e.app.state.otp_outbox and phone(e).status_code == 404


def test_an_expired_code_is_cleared_even_if_nobody_submits_it(phone_env):
    e = phone_env
    start(e)
    assert phone(e).status_code == 200
    e.clock.t += 301  # OTP_TTL is 300 s
    assert phone(e).status_code == 404 and e.id not in e.app.state.otp_outbox
    start(e)
    e.clock.t += 301
    assert code(e, sent(e)).json() == {"verified": False, "attempts_left": 0} and e.id not in e.app.state.otp_outbox  # the /code path clears too


def test_a_consumed_code_is_cleared(phone_env):
    e = phone_env
    start(e)
    assert code(e, sent(e)).json() == {"verified": True}
    assert e.id not in e.app.state.otp_outbox and phone(e).status_code == 404


def test_phone_route_never_500s_and_never_echoes_an_exception(phone_env):
    e = phone_env
    assert phone(e).status_code == 404 and phone(e).json() == {"detail": "nothing sent"}  # nothing sent: a voice-style call
    assert phone(e, "0" * 32).status_code == 404  # an unknown call
    start(e)
    with e.app.state.lock, e.app.state.store.tx():
        e.app.state.bank.execute("UPDATE otp SET used=1 WHERE call_id=?", (e.id,))  # the old 500: a code in the outbox, its row used
    r = phone(e)
    assert r.status_code == 404 and "Traceback" not in r.text and e.id not in e.app.state.otp_outbox
    start(e)
    with e.app.state.lock, e.app.state.store.tx():
        e.app.state.bank.execute("UPDATE customers SET contact=NULL WHERE id='C1001'")
    assert phone(e).status_code == 404


def test_phone_route_for_an_ended_call_is_404(phone_env):
    e = phone_env
    start(e)
    e.app.state.calls[e.id]["state"] = "ended"
    assert phone(e).status_code == 404 and e.id not in e.app.state.otp_outbox


def chat_env(tmp_path, monkeypatch, flag=True):
    """A pure chat call: no participant has joined, so the call holds no caller sid and the worker sends none."""
    monkeypatch.setenv("SYNAPSE_CHAT_VERIFY", "1") if flag else monkeypatch.delenv("SYNAPSE_CHAT_VERIFY", raising=False)
    e = make_env(tmp_path, clock=Clock())
    j = e.c.post("/calls", json={"channel": "chat"}).json()
    e.id, e.auth = j["call_id"], {"Authorization": f"Bearer {e.app.state.calls[j['call_id']]['worker_token']}"}
    return e


def test_pure_chat_call_verifies_without_a_participant_sid(tmp_path, monkeypatch):
    e = chat_env(tmp_path, monkeypatch)
    assert start(e).json() == {"sent": True}
    assert code(e, sent(e)).json() == {"verified": True}
    assert record(e)["tier"] == "strong_verified"


def test_chat_plus_voice_call_still_needs_the_callers_sid(tmp_path, monkeypatch):
    e = chat_env(tmp_path, monkeypatch)
    e.app.state.calls[e.id]["channel"] = "chat+voice"  # the switch to voice (the /voice-leg route), as the e2e test pins it
    r = start(e)
    assert (r.status_code, r.json()) == (409, {"detail": "caller not joined"})
    assert e.id not in e.app.state.otp_outbox
    assert code(e, "123456").status_code == 409


def test_pure_chat_call_keeps_the_sid_check_with_the_flag_unset(tmp_path, monkeypatch):
    e = chat_env(tmp_path, monkeypatch, flag=False)
    r = start(e)
    assert (r.status_code, r.json()) == (409, {"detail": "caller not joined"})
    assert e.id not in e.app.state.otp_outbox
    assert code(e, "123456").status_code == 409


def _row(e, cid, dob="1970-01-02"):
    with e.app.state.store.tx():
        e.app.state.bank.execute("INSERT INTO customers(id,salt,pin_hash,failures) VALUES(?,?,?,0)", (cid, b"s", b"h"))  # contact NULL, as the seed left it
        demo_seed.store_dob(e.app.state.bank, cid, dob, PEPPER)


def test_seeded_demo_caller_without_contact_gets_one_at_startup_and_verifies(env):
    _row(env, "C2001")
    assert start(env, "C2001", "1970-01-02").json() == {"verified": False, "attempts_left": MAX_DOB_FAILURES - 1}  # before the migration
    appmod._migrate(env.app.state.bank, PEPPER)
    assert start(env, "C2001", "1970-01-02").json() == {"sent": True}


def test_non_demo_customer_without_contact_is_still_refused(env):
    _row(env, "C9999")
    appmod._migrate(env.app.state.bank, PEPPER)
    assert start(env, "C9999", "1970-01-02").json()["verified"] is False


def test_decoy_c2002_still_misses_with_a_contact(env):
    _row(env, "C2002", demo_seed.DECOY_DOB)  # the seed stores the decoy's hash, so the file's DOB never matches
    appmod._migrate(env.app.state.bank, PEPPER)
    assert start(env, "C2002", "1985-05-05").json()["verified"] is False
