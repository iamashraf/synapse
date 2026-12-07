"""Voice enrolment with spoken consent (spec C2/R1): flag-gated, strong-verified callers only, a spoken yes, the sealed store,
audited, revoked by "forget my voice". Nothing is stored unless every check passes."""
import sqlite3

import numpy as np
import pytest
from test_voice_callstate import (yes, STAFF, audit, dob, keypad, make_env, second_call, staff_file, unit, voice)  # noqa: F401

from synapse.callstate.voiceprints import VoicePrints
from synapse.voiceprint import EMBEDDING_DIM

KEY = b"k" * 32
SAMPLES = [[float(x) for x in (unit(5) + 0.01 * unit(i))] for i in (6, 7, 8)]


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setenv("SYNAPSE_VOICE_ENROL", "1")


def store(tmp_path):
    seed = tmp_path / "seed.bin"
    VoicePrints({"C1002": unit(1)}).save(seed, KEY)
    key = tmp_path / "key"
    key.write_bytes(KEY)
    key.chmod(0o600)
    return seed, VoicePrints.load(seed, key)


@pytest.fixture
def strong(tmp_path, on):
    seed, vp = store(tmp_path)
    env = make_env(tmp_path, vp, consent=False)  # the rows here are the enrolment's own
    env.seed, env.db = seed, tmp_path / "a.db"
    assert keypad(env).status_code == 200  # C1001 is not enrolled; the keypad gives strong_verified
    return env


def enrol(env, consent=True, samples=SAMPLES, **kw):
    return env.c.post(f"/calls/{env.id}/voice/enrol", json={"consent": consent, "embeddings": samples}, headers=env.auth, **kw)


def consent_rows(env):
    return sqlite3.connect(env.db).execute("SELECT customer_id, granted_at, revoked_at FROM voice_consent").fetchall()


def test_a_spoken_yes_enrols_and_the_next_call_voice_matches(strong, tmp_path):
    assert enrol(strong).json() == {"enrolled": True}
    assert strong.vp.has("C1001") and VoicePrints.load(strong.seed, tmp_path / "key").has("C1001")  # sealed, on disk
    assert voice(second_call(strong), "C1001", np.mean(SAMPLES, axis=0)).json() == {"verified": True}
    acts = [(r["action"], r["outcome"]) for r in audit(strong)]
    assert ("voice_enrol_consent", "allowed") in acts and ("voice_enrol", "allowed") in acts


def test_flag_off_the_route_does_not_exist_and_nothing_is_stored(tmp_path, monkeypatch):
    monkeypatch.delenv("SYNAPSE_VOICE_ENROL", raising=False)
    _, vp = store(tmp_path)
    env = make_env(tmp_path, vp)
    keypad(env)
    assert enrol(env).status_code == 404 and not vp.has("C1001")


def test_no_consent_stores_nothing_and_is_audited_as_declined(strong):
    assert enrol(strong, consent=False).json() == {"enrolled": False}
    assert not strong.vp.has("C1001")
    assert audit(strong)[-1]["action"] == "voice_enrol_declined"
    assert strong.c.post(f"/calls/{strong.id}/voice/enrol", json={"embeddings": SAMPLES}, headers=strong.auth).status_code == 422  # absent = 422


@pytest.mark.parametrize("how", ["unverified", "voice_only"])
def test_below_strong_is_refused(tmp_path, on, how):
    seed, vp = store(tmp_path)
    VoicePrints({"C1002": unit(1), "C1001": unit(0)}).save(seed, KEY)  # the file holds both: a store with a path rereads it
    vp = VoicePrints.load(seed, tmp_path / "key")
    env = make_env(tmp_path, vp)
    if how == "voice_only":
        assert voice(env, "C1001", unit(0)).json() == {"verified": True}
    r = enrol(env)
    assert r.status_code == 403 and "tier too low" in r.json()["detail"]
    assert audit(env)[-1]["outcome"] == "refused"


def test_too_few_samples_and_an_existing_template_are_refused(strong):
    assert enrol(strong, samples=SAMPLES[:1]).status_code == 422 and not strong.vp.has("C1001")
    assert enrol(strong).status_code == 200
    assert enrol(strong).status_code == 409


def test_a_failed_store_write_leaves_no_consent_row_and_no_template(tmp_path, on):
    env = make_env(tmp_path, VoicePrints())  # no sealed store behind it
    env.db = tmp_path / "a.db"
    keypad(env)
    assert enrol(env).status_code == 503 and not env.vp.has("C1001")
    assert consent_rows(env) == []


def test_consent_row_has_a_time_and_forget_my_voice_erases_it(strong):
    enrol(strong)
    (cid, granted, revoked), = consent_rows(strong)
    assert cid == "C1001" and granted > 1e9 and revoked is None
    yes(strong)
    assert strong.c.delete(f"/calls/{strong.id}/voiceprint", headers=strong.auth).json() == {"deleted": True}
    assert consent_rows(strong) == [] and not strong.vp.has("C1001")  # erased: the consent row goes with the template
    assert "voice_consent_revoked" in [r["action"] for r in audit(strong)]
    assert voice(second_call(strong), "C1001", np.mean(SAMPLES, axis=0)).json()["verified"] is False  # the questions come back


def test_forget_me_erases_consent_and_deletes_the_template(tmp_path, on):
    _, vp = store(tmp_path)
    env = make_env(tmp_path, vp, consent=False, memory_delete=lambda cid: 0)
    env.db = tmp_path / "a.db"
    keypad(env)
    enrol(env)
    yes(env, "everything")
    assert env.c.post(f"/calls/{env.id}/forget", headers=env.auth).status_code == 200
    assert consent_rows(env) == [] and not vp.has("C1001")


def test_no_embedding_or_sample_value_reaches_the_audit_log_or_a_response(strong):
    r = enrol(strong)
    text = strong.audit_path.read_text() + r.text
    assert "embedding" not in r.text and str(SAMPLES[0][5])[:8] not in text


def test_real_sized_samples_pass_the_body_limit(strong):
    rng = np.random.default_rng(1)
    samples = [rng.normal(size=EMBEDDING_DIM).tolist() for _ in range(3)]  # full-precision floats: far over the 4 KiB default cap
    assert len(str(samples)) > 4096 and enrol(strong, samples=samples).json() == {"enrolled": True}


def test_the_consent_audit_row_carries_the_time_the_consent_row_was_stamped(strong):
    from datetime import datetime
    enrol(strong)
    row = next(r for r in audit(strong) if r["action"] == "voice_enrol_consent")
    (_, granted, _), = consent_rows(strong)
    assert abs(datetime.fromisoformat(row["ts"]).timestamp() - granted) < 5
