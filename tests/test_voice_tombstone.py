"""Opt-out tombstone: per customer a status (declined | erased) and a time, never a template, audio, feature or embedding.
Decline and voice erase write it; the full forget wipes it; it is never consent; the offer is skipped while it exists."""
import numpy as np
import pytest
from fastapi.testclient import TestClient
from peer import Peer
from test_voice_callstate import yes, ORIGIN, STAFF, staff_file, audit, keypad, make_env, record, second_call, unit, voice  # noqa: F401
from test_voice_enrol import SAMPLES, consent_rows, enrol, on, store, strong  # noqa: F401

from statedb import rows_text
from synapse.callstate import pgconn
from synapse.callstate.voiceprints import VoicePrints


def tomb(e):
    return e.app.state.bank.execute("SELECT customer_id, status FROM voice_optout").fetchall()


def status(e):
    return record(e)["voice_status"]


def test_decline_writes_a_declined_tombstone_and_the_status_says_opted_out(strong):
    assert status(strong) == "not_enrolled"
    assert enrol(strong, consent=False).json() == {"enrolled": False}
    assert tomb(strong) == [("C1001", "declined")] and status(strong) == "opted_out"
    assert not strong.vp.has("C1001") and consent_rows(strong) == []


@pytest.mark.parametrize("how", ["delete", "b3"])
def test_voice_erase_writes_an_erased_tombstone(strong, how):
    assert enrol(strong).json() == {"enrolled": True} and status(strong) == "enrolled" and tomb(strong) == []
    if how == "delete":
        yes(strong)
        strong.c.delete(f"/calls/{strong.id}/voiceprint", headers=strong.auth)
    else:
        strong.c.post(f"/calls/{strong.id}/voice/forget", json={}, headers={"X-Keypad-Token": strong.keypad})
    assert tomb(strong) == [("C1001", "erased")] and status(strong) == "opted_out"
    assert not strong.vp.has("C1001") and consent_rows(strong) == []


def full_forget(e, how):
    if how == "call":
        yes(e, "everything")
        return e.c.post(f"/calls/{e.id}/forget", headers=e.auth)
    staff = TestClient(Peer(e.app, "retention"), base_url=ORIGIN, headers={"Origin": ORIGIN, **STAFF})
    return staff.post("/admin/customers/C1001/forget")


@pytest.mark.parametrize("how", ["call", "admin"])
def test_full_forget_wipes_the_tombstone_too(tmp_path, on, staff_file, how):
    seed, vp = store(tmp_path)
    e = make_env(tmp_path, vp, consent=False, memory_delete=lambda cid: 0)
    assert keypad(e).status_code == 200
    enrol(e, consent=False)
    assert tomb(e) == [("C1001", "declined")]
    assert full_forget(e, how).json() == {"done": True}
    assert tomb(e) == []


def test_full_forget_after_a_voice_erase_leaves_nothing(tmp_path, on, staff_file):
    seed, vp = store(tmp_path)
    e = make_env(tmp_path, vp, consent=False, memory_delete=lambda cid: 0)
    keypad(e)
    enrol(e)
    yes(e)
    e.c.delete(f"/calls/{e.id}/voiceprint", headers=e.auth)
    assert tomb(e) == [("C1001", "erased")]
    assert full_forget(e, "admin").json() == {"done": True}
    assert tomb(e) == [] and not vp.has("C1001") and not e.app.state.bank.execute("SELECT 1 FROM voice_consent").fetchall()


def test_a_failed_full_forget_keeps_the_tombstone(tmp_path, on, staff_file):
    def boom(cid):
        raise RuntimeError("down")
    seed, vp = store(tmp_path)
    e = make_env(tmp_path, vp, consent=False, memory_delete=boom)
    keypad(e)
    enrol(e, consent=False)
    assert full_forget(e, "admin").json()["done"] is False and tomb(e) == [("C1001", "declined")]


def test_a_tombstone_is_not_consent_a_no_stays_a_no(strong):
    enrol(strong, consent=False)
    r = enrol(strong, consent=False)
    assert r.json() == {"enrolled": False} and not strong.vp.has("C1001") and consent_rows(strong) == []
    assert voice(second_call(strong), "C1001", unit(0)).json()["verified"] is False
    assert tomb(strong) == [("C1001", "declined")]


def test_a_fresh_yes_enrols_and_clears_the_tombstone_only_after_the_consent_row(strong):
    enrol(strong, consent=False)
    assert enrol(strong).json() == {"enrolled": True}
    assert tomb(strong) == [] and len(consent_rows(strong)) == 1 and status(strong) == "enrolled"


def test_a_failed_enrol_after_a_fresh_yes_keeps_the_tombstone(strong, monkeypatch):
    enrol(strong, consent=False)

    def boom(*a, **k):
        raise OSError("disk")
    monkeypatch.setattr(strong.vp, "enrol", boom)
    assert enrol(strong).status_code == 503
    assert tomb(strong) == [("C1001", "declined")] and consent_rows(strong) == []


def test_the_tombstone_table_holds_no_biometric_column_or_value(strong):
    enrol(strong, consent=False)
    cols = pgconn.columns(strong.app.state.bank, "voice_optout")
    assert sorted(cols) == ["at", "customer_id", "status"]
    assert all(str(unit(0)[0]) != c for c in cols)


def test_admin_summary_is_counts_only_and_needs_the_staff_token(tmp_path, on, staff_file):
    seed, vp = store(tmp_path)  # C1002 enrolled with consent below
    e = make_env(tmp_path, vp, consent=True)
    keypad(e)
    url = "/staff/voice/summary"
    assert e.c.get(url).status_code == 403
    assert e.c.get(url, headers=STAFF).json() == {"enrolled": 1, "opted_out": 0, "erased": 0}
    enrol(e, consent=False)
    r = e.c.get(url, headers=STAFF)
    assert r.json() == {"enrolled": 1, "opted_out": 1, "erased": 0} and "C100" not in r.text
    with e.app.state.store.tx():
        e.app.state.bank.execute("UPDATE voice_optout SET status='erased'")
    assert e.c.get(url, headers=STAFF).json() == {"enrolled": 1, "opted_out": 0, "erased": 1}


def test_no_biometric_value_reaches_the_audit_or_db_with_a_tombstone(strong):
    rng = np.random.default_rng(7)
    samples = [rng.normal(size=256).tolist() for _ in range(3)]
    digits = [repr(samples[0][i])[:10] for i in (3, 9, 100)]
    enrol(strong, samples=samples)
    strong.c.delete(f"/calls/{strong.id}/voiceprint", headers=strong.auth)
    dump = rows_text(strong.app.state.bank) + strong.audit_path.read_text()
    assert all(d not in dump for d in digits)
