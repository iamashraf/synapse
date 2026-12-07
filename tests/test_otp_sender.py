"""The one-time code sender: the interface, the demo-phone sender, startup fail-closed, and call-state's send-failure path."""
import json
import logging
import traceback

import pytest

from synapse.audit.chain import Chain
from synapse.audit.keys import KeyRing, keygen
from synapse.callstate import app as appmod
from synapse.callstate.otp_sender import DEMO_CONTACTS, DemoPhoneSender, SendFailed, sender_from_env
from synapse.demo_secrets import DEMO_DOBS
from test_voice_callstate import WRONG_DOB, Clock, audit, make_env

DOB = DEMO_DOBS["C1001"].isoformat()
DEMO = DEMO_CONTACTS["C1001"]
CODE = "482915"
REAL = ("+44 20 7946 0000", "+442079460000", "07700900101", "+1 (555) 010-0199", "+447700900101", "someone@example.com", "")


# ---- the contract: every sender passes these ----

SENDERS = [DemoPhoneSender]  # a production provider adds its class here (with a test double for its transport)


@pytest.mark.parametrize("make", SENDERS)
def test_contract_send_then_withdraw_is_idempotent(make):
    s = make()
    s.send("call-1", DEMO, CODE)
    s.withdraw("call-1")
    s.withdraw("call-1")  # twice, and for a call never sent to: no error
    s.withdraw("never")


@pytest.mark.parametrize("make", SENDERS)
def test_contract_a_refusal_is_send_failed_and_names_neither_code_nor_contact(make):
    with pytest.raises(SendFailed) as e:
        make().send("call-1", "+44 20 7946 0000", CODE)
    assert CODE not in str(e.value) and "7946" not in str(e.value)


# ---- the demo-phone sender ----

def test_demo_send_then_peek_then_withdraw():
    s = DemoPhoneSender()
    assert s.peek("call-1") is None
    s.send("call-1", DEMO, CODE)
    assert s.peek("call-1") == CODE and s.outbox == {"call-1": CODE}
    s.withdraw("call-1")
    assert s.peek("call-1") is None and s.outbox == {}


@pytest.mark.parametrize("contact", REAL)
def test_demo_sender_refuses_every_contact_that_is_not_a_demo_caller(contact):
    s = DemoPhoneSender()
    with pytest.raises(SendFailed, match="^not a demo contact$"):
        s.send("call-1", contact, CODE)
    assert s.outbox == {}


def test_demo_sender_holds_no_code_in_its_repr_or_the_log(caplog):
    caplog.set_level(logging.DEBUG)
    s = DemoPhoneSender()
    s.send("call-1", DEMO, CODE)
    assert CODE not in repr(s) and CODE not in str(s) and CODE not in caplog.text


# ---- OTP_SENDER ----

@pytest.mark.parametrize("env", [{}, {"OTP_SENDER": ""}])
def test_unset_or_empty_is_no_sender(env):
    assert sender_from_env(env) is None


@pytest.mark.parametrize("tls", ["", "0"])
def test_demo_phone_builds_outside_the_product_posture(tls):
    assert isinstance(sender_from_env({"OTP_SENDER": "demo_phone", "SYNAPSE_REQUIRE_TLS": tls}), DemoPhoneSender)


@pytest.mark.parametrize("tls", ["1", "true", "yes"])
def test_demo_phone_is_refused_in_the_product_posture(tls):
    with pytest.raises(ValueError, match="^the demo phone sender is refused in the product posture$"):
        sender_from_env({"OTP_SENDER": "demo_phone", "SYNAPSE_REQUIRE_TLS": tls})


def test_an_unknown_sender_names_the_allowed_values_and_never_echoes_the_input():
    with pytest.raises(ValueError) as e:
        sender_from_env({"OTP_SENDER": "twilio-secret-xyz"})
    assert "demo_phone" in str(e.value) and "twilio" not in str(e.value)


# ---- call-state startup: fail closed ----

def test_chat_verify_without_a_sender_refuses_to_start(tmp_path, monkeypatch):
    monkeypatch.setenv("SYNAPSE_CHAT_VERIFY", "1")
    monkeypatch.delenv("OTP_SENDER", raising=False)
    with pytest.raises(ValueError, match="OTP_SENDER"):
        make_env(tmp_path)


def test_chat_verify_with_the_demo_sender_in_the_product_posture_refuses_to_start(tmp_path, monkeypatch):
    monkeypatch.setenv("SYNAPSE_CHAT_VERIFY", "1")
    monkeypatch.setenv("OTP_SENDER", "demo_phone")
    monkeypatch.setenv("SYNAPSE_REQUIRE_TLS", "1")
    with pytest.raises(ValueError, match="product posture"):
        make_env(tmp_path)


def test_the_outbox_is_the_demo_senders_dict(tmp_path, monkeypatch):
    monkeypatch.setenv("OTP_SENDER", "demo_phone")
    e = make_env(tmp_path)
    start(e)
    assert len(e.app.state.otp_outbox[e.id]) == 6


# ---- call-state: a failed send leaves no live code ----

class Failing:
    """Writes its outbox as if it delivered, then fails: the mutation a half-sent provider would make."""

    def __init__(self, exc=SendFailed("provider down")):
        self.outbox, self.exc, self.sends, self.withdrawn = {}, exc, 0, []

    def send(self, call_id, contact, code):
        self.sends += 1
        self.outbox[call_id] = code
        raise self.exc

    def withdraw(self, call_id):
        self.withdrawn.append(call_id)
        self.outbox.pop(call_id, None)


def start(e, cid="C1001", dob=DOB):
    return e.c.post(f"/calls/{e.id}/chat/verify/start", json={"customer_id": cid, "dob": dob}, headers=e.auth)


def live_rows(e):
    return e.app.state.bank.execute("SELECT COUNT(*) FROM otp WHERE call_id=? AND used=0", (e.id,)).fetchone()[0]


@pytest.mark.parametrize("exc", [SendFailed("provider down"), RuntimeError("provider detail XYZZY")])
def test_a_failed_send_leaves_no_live_code(tmp_path, monkeypatch, caplog, exc):
    caplog.set_level(logging.DEBUG)
    f = tmp_path / "staff_token"
    f.write_text("tok" * 12)
    f.chmod(0o600)
    monkeypatch.setenv("STAFF_TOKEN_FILE", str(f))
    monkeypatch.setenv("SYNAPSE_SIMULATOR", "1")
    s = Failing(exc)
    e = make_env(tmp_path, clock=Clock(), otp_sender=s)
    assert start(e).json() == {"sent": False, "unavailable": True}
    assert live_rows(e) == 0 and s.withdrawn[-1] == e.id and s.outbox == {}
    assert ("otp_issued", "refused", "code not sent") in [(r["action"], r["outcome"], r.get("reason")) for r in audit(e)]
    assert e.c.get(f"/staff/simulator/phone/{e.id}", headers={"X-Staff-Token": "tok" * 12}).status_code == 404
    assert "registered contact" not in caplog.text and "XYZZY" not in caplog.text  # the type only, never the message
    assert e.c.post(f"/calls/{e.id}/chat/verify/code", json={"code": "000000"}, headers=e.auth).json() == \
        {"verified": False, "attempts_left": 0}


@pytest.mark.parametrize("dob", [DOB, WRONG_DOB])
def test_without_a_sender_the_start_route_refuses_before_the_date_check(tmp_path, monkeypatch, dob):
    monkeypatch.delenv("SYNAPSE_CHAT_VERIFY", raising=False)
    monkeypatch.delenv("OTP_SENDER", raising=False)
    e = make_env(tmp_path)
    assert start(e, dob=dob).json() == {"sent": False, "unavailable": True}
    bank = e.app.state.bank
    assert bank.execute("SELECT COUNT(*) FROM otp").fetchone()[0] == 0  # no issue spent
    assert bank.execute("SELECT COUNT(*) FROM dob_failure_log").fetchone()[0] == 0  # no date tried
    assert e.app.state.otp_outbox == {} and ("chat_verify_start", "refused", "code not sent") in rows(e)


class Leaky:
    """A provider that puts the code in its error, then fails to withdraw: the probe for exception chaining."""

    def __init__(self, withdraw_fails):
        self.code, self.withdraw_fails = None, withdraw_fails

    def send(self, call_id, contact, code):
        self.code = code
        raise RuntimeError(f"provider rejected {code}")

    def withdraw(self, call_id):
        if self.withdraw_fails and self.code:
            raise RuntimeError("withdraw failed")


@pytest.mark.parametrize("withdraw_fails", [False, True])
def test_a_code_in_a_provider_error_reaches_no_log_or_traceback(tmp_path, caplog, withdraw_fails):
    caplog.set_level(logging.DEBUG)
    s = Leaky(withdraw_fails)
    e = make_env(tmp_path, otp_sender=s)
    text = ""
    try:
        r = start(e)
        assert r.json() == {"sent": False, "unavailable": True}
    except RuntimeError as exc:  # the TestClient re-raises what uvicorn would log in full
        assert withdraw_fails
        text = "".join(traceback.format_exception(exc))
        assert "withdraw failed" in text
    assert s.code and s.code not in text
    assert s.code not in caplog.text + "".join(traceback.format_exception(*r.exc_info) for r in caplog.records if r.exc_info)
    assert live_rows(e) == 0


def test_the_end_of_a_call_withdraws_its_code(tmp_path, monkeypatch):
    monkeypatch.setenv("OTP_SENDER", "demo_phone")
    e = make_env(tmp_path)
    start(e)
    assert e.id in e.app.state.otp_outbox
    assert e.c.post(f"/calls/{e.id}/end", headers={"X-Keypad-Token": e.keypad}).status_code < 300
    assert e.id not in e.app.state.otp_outbox


def test_the_demo_outbox_is_bounded_oldest_first():
    s = DemoPhoneSender(cap=3)
    for i in range(5):
        s.send(f"call-{i}", DEMO, f"{i:06d}")
    assert list(s.outbox) == ["call-2", "call-3", "call-4"]
    s.send("call-2", DEMO, "999999")  # a resend is the newest
    s.send("call-5", DEMO, "555555")
    assert list(s.outbox) == ["call-4", "call-2", "call-5"]


def test_a_customer_with_a_real_number_is_never_sent_a_code(tmp_path, monkeypatch):
    monkeypatch.setenv("OTP_SENDER", "demo_phone")
    e = make_env(tmp_path)
    with e.app.state.store.tx():
        e.app.state.bank.execute("UPDATE customers SET contact='+44 20 7946 0000' WHERE id='C1001'")
    assert start(e).json() == {"sent": False, "unavailable": True}
    assert live_rows(e) == 0 and e.app.state.otp_outbox == {}


# ---- the oracle: the sender is only reached after a date match ----

def test_unknown_known_wrong_date_and_no_date_on_file_do_the_same_scrypt_work(tmp_path, monkeypatch):
    """No timing oracle: every miss costs one date hash, whether or not the id exists or has a date on file."""
    n, real = [], appmod._scrypt
    monkeypatch.setattr(appmod, "_scrypt", lambda *a: (n.append(1), real(*a))[1])
    out = {}
    for name, cid, dob in (("unknown", "C9999", DOB), ("wrong", "C1001", WRONG_DOB), ("nodob", "C1002", DOB)):
        e = make_env(tmp_path, name=name, otp_sender=Counting())
        with e.app.state.store.tx():
            e.app.state.bank.execute("UPDATE customers SET dob_hash=NULL WHERE id='C1002'")
        n.clear()
        out[name] = (start(e, cid, dob).json(), len(n))
    assert out["unknown"] == out["wrong"] == out["nodob"] == ({"verified": False, "attempts_left": 2}, 1)


class Counting(DemoPhoneSender):
    def __init__(self):
        super().__init__()
        self.sends = 0

    def send(self, call_id, contact, code):
        self.sends += 1
        super().send(call_id, contact, code)


def rows(e):
    return [(r["action"], r["outcome"], r.get("reason")) for r in audit(e) if r["action"] in ("chat_verify_start", "otp_issued")]


def test_an_unknown_id_and_a_wrong_date_look_the_same_and_send_nothing(tmp_path):
    out = {}
    for name, cid, dob in (("unknown", "C9999", DOB), ("wrong", "C1001", WRONG_DOB)):
        s = Counting()
        e = make_env(tmp_path, name=name, otp_sender=s)
        out[name] = (start(e, cid, dob).json(), rows(e), s.sends)
    assert out["unknown"] == out["wrong"] == ({"verified": False, "attempts_left": 2}, [("chat_verify_start", "refused", "no match")], 0)


def test_a_failed_send_counts_no_date_failure_but_one_issue(tmp_path):
    e = make_env(tmp_path, otp_sender=Failing())
    for _ in range(3):
        assert start(e).json() == {"sent": False, "unavailable": True}
    assert e.app.state.bank.execute("SELECT COUNT(*) FROM dob_failure_log").fetchone()[0] == 0
    assert start(e).json() == {"verified": False, "attempts_left": 3}  # MAX_OTP_ISSUES: a failing provider is not hammered


# ---- the code is nowhere but the demo phone ----

def test_a_full_chat_verify_leaves_the_code_in_no_log_audit_chain_stream_span_or_record(tmp_path, monkeypatch, caplog, mem):
    caplog.set_level(logging.DEBUG)
    monkeypatch.setenv("OTP_SENDER", "demo_phone")
    keygen(tmp_path / "keys")
    chain = Chain("callstate", tmp_path / "chain", KeyRing(tmp_path / "keys"))
    chain.open()
    provider, exporter = mem
    e = make_env(tmp_path, clock=Clock(), audit_chain=chain, tracer_provider=provider)
    start(e)
    code = e.app.state.otp_outbox[e.id]
    assert e.c.post(f"/calls/{e.id}/chat/verify/code", json={"code": code}, headers=e.auth).json() == {"verified": True}
    seen = caplog.text + e.audit_path.read_text() + json.dumps(e.c.get(f"/calls/{e.id}/record", headers=e.auth).json())
    seen += repr(e.app.state.store.inbound_after(e.id, 0, limit=1000)) + repr(e.app.state.calls[e.id])
    e.c.post(f"/calls/{e.id}/end", headers={"X-Keypad-Token": e.keypad})
    seen += e.c.get(f"/calls/{e.id}/chat/stream", headers={"X-Keypad-Token": e.keypad}).text  # the customer's stream
    seen += "".join(f.read_text() for f in sorted(chain.log_dir.glob("audit-*.jsonl")))  # the signed audit chain
    seen += json.dumps([{"name": s.name, "attrs": dict(s.attributes or {}), "events": [dict(ev.attributes or {}) for ev in s.events]}
                        for s in exporter.get_finished_spans()], default=str)
    assert chain.log_dir.glob("audit-*.jsonl") and exporter.get_finished_spans()
    assert code not in seen and "registered contact **" in caplog.text and DEMO not in caplog.text
    assert appmod.DEMO_CONTACTS is DEMO_CONTACTS  # demo_seed reads it from app


class WithdrawRaises(Failing):
    def withdraw(self, call_id):
        raise RuntimeError("withdraw failed XYZZY")


def test_a_provider_whose_withdraw_raises_does_not_abort_the_end_of_a_call(tmp_path, monkeypatch, caplog):
    caplog.set_level(logging.DEBUG)
    s = WithdrawRaises()
    e = make_env(tmp_path, otp_sender=s)
    r = e.c.post(f"/calls/{e.id}/end", headers={"X-Keypad-Token": e.keypad})
    assert r.status_code < 300
    assert "XYZZY" not in caplog.text and "RuntimeError" in caplog.text  # the type only
