"""T1: chat verification in call-state, DOB then a one-time code. The policy/TLS rows for the two routes belong to d1, so
the `rows` fixture adds them in memory; drop it when the real rows land."""
import hmac
import json
import time

import pytest

from synapse.callstate import app as appmod
from synapse.callstate.app import MAX_DOB_FAILURES, _dob_hash
from synapse.demo_secrets import DEMO_DOBS
from synapse.policy.model import ActionSpec, Rule
from synapse.policy.routes import CALLSTATE_ROUTES, RouteSpec
from synapse.policy.rules import ACTIONS, AGENT, CAP, INTERNAL, RULES
from synapse.tls import policies as tls
from test_voice_callstate import PEPPER, WRONG_DOB, Clock, audit, make_env, new_call, record, second_call

DOB = DEMO_DOBS["C1001"].isoformat()
START, CODE = "call.chat_verify_start", "call.chat_verify_code"


@pytest.fixture(autouse=True)
def rows(monkeypatch):
    monkeypatch.setitem(CALLSTATE_ROUTES, "POST /calls/{call_id}/chat/verify/start", RouteSpec(START, frozenset({"internal"})))
    monkeypatch.setitem(CALLSTATE_ROUTES, "POST /calls/{call_id}/chat/verify/code", RouteSpec(CODE, frozenset({"internal"})))
    monkeypatch.setitem(tls.CALLSTATE, "POST /calls/{call_id}/chat/verify/start", frozenset({"agent"}))
    monkeypatch.setitem(tls.CALLSTATE, "POST /calls/{call_id}/chat/verify/code", frozenset({"agent"}))
    rule = Rule("T1", frozenset({START, CODE}), listeners=INTERNAL, identities=AGENT, audiences=CAP, conditions=("bound_to_call",))
    spec = ActionSpec(state_changing=True, audit_allow=True)

    class D(appmod.Decider):
        def __init__(self, *a, **k):
            super().__init__(*a, rules=RULES + (rule,), actions={**ACTIONS, START: spec, CODE: spec}, **k)
    monkeypatch.setattr(appmod, "Decider", D)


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
