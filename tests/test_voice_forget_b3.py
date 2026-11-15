"""B3: the caller page's POST /calls/{id}/voice/forget erases the template AND the consent rows (the same erase as
DELETE /voiceprint), only for a strong-verified call's own customer, audited with no biometric content."""
import numpy as np
import pytest
from test_voice_callstate import audit, keypad, make_env, second_call, unit, voice  # noqa: F401

from synapse.callstate.voiceprints import VoicePrints


@pytest.fixture
def env(tmp_path):
    e = make_env(tmp_path, VoicePrints({"C1001": unit(0), "C1002": unit(1)}))
    assert keypad(e).status_code == 200  # strong_verified as C1001
    return e


def forget(e, token=None, call_id=None):
    return e.c.post(f"/calls/{call_id or e.id}/voice/forget", json={}, headers={"X-Keypad-Token": e.keypad if token is None else token})


def consents(e):
    return [r[0] for r in e.app.state.bank.execute("SELECT customer_id FROM voice_consent")]


def test_forget_deletes_template_and_consent_rows_and_the_next_call_cannot_voice_match(env):
    assert forget(env).json() == {"deleted": True}
    assert not env.vp.has("C1001") and "C1001" not in consents(env)
    assert voice(second_call(env), "C1001", unit(0)).json()["verified"] is False


def test_repeat_deletes_nothing_and_the_audit_holds_no_vector(env):
    forget(env)
    assert forget(env).json() == {"deleted": False}
    rows = audit(env)
    assert any(r["action"] == "forget_voiceprint" and r["outcome"] == "allowed" for r in rows)
    assert any(r["action"] == "voice_consent_revoked" for r in rows)
    assert not any(str(unit(0)[0]) in str(r) for r in rows)


def test_without_the_calls_token_nothing_is_deleted(env):
    other = second_call(env)  # a different call's token, and no token at all
    for tok in ("", "KPT-wrong", other.keypad):
        assert forget(env, tok).status_code == 403
    assert env.vp.has("C1001") and "C1001" in consents(env)


def test_below_strong_is_refused_409_and_keeps_everything(env):
    other = second_call(env)
    assert voice(other, "C1001", unit(0)).json() == {"verified": True}  # voice_verified only
    r = forget(other, other.keypad)
    assert r.status_code == 409 and env.vp.has("C1001") and "C1001" in consents(env)


def test_it_erases_only_the_calls_own_customer(env):
    forget(env)
    assert env.vp.has("C1002") and consents(env) == ["C1002"]
