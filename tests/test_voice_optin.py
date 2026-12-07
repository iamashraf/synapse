"""Opt-in voice authentication: seeded demo voices carry consent, erase removes template and consent, a failed voice match
never blocks a call, enrolment is never required, and the opt-in status is visible without any template."""
import logging
import sqlite3

import numpy as np
import pytest
from test_voice_callstate import (yes, STAFF, audit, keypad, make_env, new_call, record, second_call, staff_file, unit, voice)  # noqa: F401
from test_voice_enrol import KEY, SAMPLES, consent_rows, enrol, on, store, strong  # noqa: F401

from statedb import rows_text
from synapse.callstate.voiceprints import VoicePrints


def seeded_env(tmp_path, monkeypatch):
    key = tmp_path / "key"
    key.write_bytes(KEY)
    key.chmod(0o600)
    seed = tmp_path / "seed.bin"
    VoicePrints({"C1001": unit(0)}).save(seed, KEY)
    monkeypatch.setenv("VOICEPRINT_SEED", str(seed))
    monkeypatch.setenv("VOICEPRINT_KEY_FILE", str(key))
    return make_env(tmp_path, voiceprints=None, consent=False)  # no hand-made consent row: the seed must carry its own


def test_a_seeded_demo_voice_verifies_because_the_seed_carries_consent(tmp_path, monkeypatch):
    e = seeded_env(tmp_path, monkeypatch)
    assert voice(e, "C1001", unit(0)).json() == {"verified": True}
    assert [r[0] for r in e.app.state.bank.execute("SELECT customer_id FROM voice_consent WHERE revoked_at IS NULL")] == ["C1001"]


def test_a_restart_does_not_stack_consent_rows(tmp_path, monkeypatch):
    seeded_env(tmp_path, monkeypatch)
    e = seeded_env(tmp_path, monkeypatch)  # same state file, same seed
    assert e.app.state.bank.execute("SELECT COUNT(*) FROM voice_consent").fetchone()[0] == 1


def test_a_template_without_consent_never_matches(tmp_path):
    e = make_env(tmp_path, VoicePrints({"C1001": unit(0)}), consent=False)
    assert voice(e, "C1001", unit(0)).json()["verified"] is False


def test_erase_removes_the_template_and_the_consent_and_the_next_call_asks_again(strong):
    enrol(strong)
    yes(strong)
    assert strong.c.delete(f"/calls/{strong.id}/voiceprint", headers=strong.auth).json() == {"deleted": True}
    assert not strong.vp.has("C1001") and consent_rows(strong) == []
    assert not VoicePrints.load(strong.seed, strong.seed.parent / "key").has("C1001")  # gone from the sealed file too
    assert voice(second_call(strong), "C1001", np.mean(SAMPLES, axis=0)).json()["verified"] is False


def test_erase_needs_strong_verification_and_a_refused_erase_keeps_everything(strong):
    enrol(strong)
    other = second_call(strong)
    assert voice(other, "C1001", np.mean(SAMPLES, axis=0)).json() == {"verified": True}  # voice_verified only
    assert other.c.delete(f"/calls/{other.id}/voiceprint", headers=other.auth).status_code == 403
    assert strong.vp.has("C1001") and len(consent_rows(strong)) == 1


def test_a_failed_match_does_not_block_the_call_the_keypad_still_verifies(tmp_path):
    e = make_env(tmp_path, VoicePrints({"C1001": unit(0)}))
    for _ in range(3):
        assert voice(e, "C1001", unit(5)).json()["verified"] is False
    assert voice(e, "C1001", unit(0)).status_code == 403  # per-call voice cap reached
    assert keypad(e).status_code == 200 and record(e)["tier"] == "strong_verified"


def test_a_caller_with_no_voiceprint_is_never_asked_by_call_state_and_never_blocked(tmp_path, on):
    e = make_env(tmp_path, VoicePrints({}), consent=False)
    assert voice(e, "C1001", unit(0)).json()["verified"] is False
    assert keypad(e).status_code == 200 and record(e)["voice_optin"] is False
    assert consent_rows_of(e) == []


def consent_rows_of(e):
    return e.app.state.bank.execute("SELECT * FROM voice_consent").fetchall()


def test_status_in_the_record_is_a_boolean_never_a_template(strong):
    assert record(strong)["voice_optin"] is False
    enrol(strong)
    r = record(strong)
    assert r["voice_optin"] is True and "embedding" not in str(r)
    yes(strong)
    strong.c.delete(f"/calls/{strong.id}/voiceprint", headers=strong.auth)
    assert record(strong)["voice_optin"] is False


def test_status_is_false_for_a_template_with_no_live_consent(tmp_path, on):
    e = make_env(tmp_path, VoicePrints({"C1001": unit(0)}), consent=False)
    keypad(e)
    assert record(e)["voice_optin"] is False


def test_enrol_attempts_without_consent_store_nothing_and_no_row(strong):
    assert enrol(strong, consent=False).json() == {"enrolled": False}
    assert not strong.vp.has("C1001") and consent_rows(strong) == []


def test_nothing_biometric_reaches_logs_traces_audit_or_the_bank_file(tmp_path, on, caplog):
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    _, vp = store(tmp_path)
    env = make_env(tmp_path, vp, consent=False, tracer_provider=provider)
    env.db = tmp_path / "a.db"
    assert keypad(env).status_code == 200
    rng = np.random.default_rng(7)
    samples = [rng.normal(size=256).tolist() for _ in range(3)]
    digits = [repr(samples[0][i])[:10] for i in (3, 9, 100)]
    with caplog.at_level(logging.DEBUG):
        assert enrol(env, samples=samples).json() == {"enrolled": True}
        probe = np.mean(samples, axis=0)
        voice(second_call(env), "C1001", probe)
        yes(env)
        env.c.delete(f"/calls/{env.id}/voiceprint", headers=env.auth)
    spans = "\n".join(f"{sp.name} {dict(sp.attributes or {})!r} {[(e.name, dict(e.attributes or {})) for e in sp.events]!r}" for sp in exporter.get_finished_spans())
    haystacks = (env.audit_path.read_text(), caplog.text, rows_text(env.app.state.bank), spans)
    assert spans and all(d not in h for d in digits for h in haystacks)


def test_admin_status_shows_booleans_only_and_follows_enrol_and_erase(strong):
    url = "/staff/customers/C1001/voice"
    assert strong.c.get(url).status_code == 403  # no token
    assert strong.c.get(url, headers=STAFF).json() == {"enrolled": False, "consent": False}
    enrol(strong)
    r = strong.c.get(url, headers=STAFF)
    assert r.json() == {"enrolled": True, "consent": True} and "embedding" not in r.text
    yes(strong)
    strong.c.delete(f"/calls/{strong.id}/voiceprint", headers=strong.auth)
    assert strong.c.get(url, headers=STAFF).json() == {"enrolled": False, "consent": False}
