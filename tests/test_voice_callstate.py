from synapse.callstate import pgconn
import statedb
import json
import logging
import os
import re
import sqlite3
from types import SimpleNamespace

import numpy as np
import pytest
from fastapi.testclient import TestClient
from peer import Peer

import seeded
from synapse.pki.spec import AGENTS
from synapse.callstate.app import (MAX_VOICE_ATTEMPTS, MAX_VOICE_FAILURES, _dob_hash, create_app)
from synapse.callstate import customer_refs as refs
from synapse.callstate.limits import InMemoryCallLimiter
from synapse.callstate.voiceprints import VoicePrints
from synapse.demo_secrets import DEMO_DOBS, dob_patterns, scan
from synapse.tiers import meets_tier
from synapse.voiceprint import EMBEDDING_DIM

ORIGIN = "http://127.0.0.1:8800"
PEPPER = "p" * 32
DOB = DEMO_DOBS["C1001"].isoformat()
WRONG_DOB = "1999-01-01"


class NoDispatch:
    def dispatch(self, agent_name, room, metadata):
        pass


class Clock:
    t = 1000.0

    def __call__(self):
        return self.t


def unit(i):
    v = np.zeros(EMBEDDING_DIM)
    v[i] = 1.0
    return v


def make_env(tmp_path, voiceprints="default", threshold=0.5, pepper=PEPPER, clock=None, tracer_provider=None, name="a", consent=True, **extra):
    if voiceprints == "default":
        voiceprints = VoicePrints({"C1001": unit(0)})
    kw = {"clock": clock} if clock else {}
    kw |= extra
    app = create_app(dispatcher=NoDispatch(), audit_path=str(tmp_path / f"{name}.jsonl"), voiceprints=voiceprints,
                     voice_threshold=threshold, dob_pepper=pepper, tracer_provider=tracer_provider,
                     state_db=str(tmp_path / f"{name}.db"),
                     limiter=InMemoryCallLimiter(1000, 60, 1000, 600, 10000, 1000), **kw)
    c = TestClient(app, base_url=ORIGIN, headers={"Origin": ORIGIN})
    with app.state.lock, app.state.store.tx():
        for cid in (voiceprints._t if consent and voiceprints is not None else ()) or ("C1001",) * (consent and voiceprints is None):  # as the enrolment that stored each template left it
            app.state.bank.execute("INSERT INTO voice_consent(customer_id, call_id, granted_at) VALUES (?,?,1.0)", (cid, "x"))
    return new_call(SimpleNamespace(c=c, app=app, audit_path=tmp_path / f"{name}.jsonl", vp=voiceprints))


def new_call(env):
    j = env.c.post("/calls").json()
    env.id, env.keypad = j["call_id"], j["keypad_token"]
    env.auth = {"Authorization": f"Bearer {env.app.state.calls[env.id]['worker_token']}", "X-Caller-Sid": "PA_first"}
    env.c.post(f"/calls/{env.id}/caller_joined", json={"sid": "PA_first"}, headers=env.auth)  # the call records its first participant
    return env


def second_call(env):
    other = SimpleNamespace(**vars(env))
    return new_call(other)


def post_voice(env, cid, emb, **kw):
    return env.c.post(f"/calls/{env.id}/voice/verify", json={"customer_id": cid, "embedding": emb}, headers=env.auth, **kw)


def voice(env, cid, vec):
    return post_voice(env, cid, [float(x) for x in vec])


def dob(env, iso):
    return env.c.post(f"/calls/{env.id}/dob", json={"dob": iso}, headers=env.auth)


def keypad(env, cid="C1001", pin="4821", last4="1111"):
    return env.c.post(f"/calls/{env.id}/verify", json={"customer_id": cid, "pin": pin, "card_last4": last4},
                      headers={"X-Keypad-Token": env.keypad})


def record(env):
    return env.c.get(f"/calls/{env.id}/record", headers=env.auth).json()


def state(env):
    return env.c.get(f"/calls/{env.id}/state", headers=env.auth).json()


def audit(env):
    return [json.loads(l) for l in env.audit_path.read_text().splitlines()]


def act(env, name, card=""):
    return env.c.post(f"/calls/{env.id}/action/{name}", json={"card": card}, headers=env.auth)


def handoff(env, to):
    return env.c.post(f"/calls/{env.id}/handoff", json={"to": to}, headers=env.auth)


STAFF = {"X-Staff-Token": "s" * 40}


@pytest.fixture(autouse=True)
def staff_file(tmp_path, monkeypatch):
    f = tmp_path / "staff"
    f.write_text(STAFF["X-Staff-Token"] + "\n")
    f.chmod(0o600)
    monkeypatch.setenv("STAFF_TOKEN_FILE", str(f))


@pytest.fixture
def env(tmp_path):
    return make_env(tmp_path)


@pytest.fixture
def voiced(env):
    assert voice(env, "C1001", unit(0)).json() == {"verified": True}
    return env


# ---- voice verify ----

def test_matching_probe_sets_voice_verified(env):
    assert voice(env, "C1001", unit(0)).json() == {"verified": True}
    assert record(env)["tier"] == "voice_verified" and state(env) == {"state": "verified", "tier": "voice_verified", "customer_id": "C1001", "forget_ok": True,
        "agent": "front_door", "episode": {"intent": "", "done": [], "pending": [], "hops": 0}}
    assert audit(env)[-1]["action"] == "voice_verify" and audit(env)[-1]["outcome"] == "allowed"


def test_probe_below_threshold_refused(env):
    assert voice(env, "C1001", unit(1)).json() == {"verified": False, "attempts_left": 2}
    assert record(env)["tier"] == "unverified"


def test_response_never_contains_score(env):
    r = voice(env, "C1001", np.full(EMBEDDING_DIM, 0.0625))
    assert set(r.json()) <= {"verified", "attempts_left"}
    assert not re.search(r"\d\.\d", r.text + json.dumps(audit(env)))


def test_unknown_unenrolled_wrong_and_locked_look_identical(tmp_path, env):
    wrong = voice(env, "C1001", unit(1))
    unknown = voice(env, "C9999", unit(0))
    unenrolled = voice(env, "C1002", unit(0))
    assert wrong.json() == {"verified": False, "attempts_left": 2}
    assert unknown.json() == {"verified": False, "attempts_left": 1}
    assert unenrolled.json() == {"verified": False, "attempts_left": 0}
    assert wrong.status_code == unknown.status_code == unenrolled.status_code == 200
    # the audit rows differ in nothing but the call's own bookkeeping
    assert {(r["action"], r["outcome"], r["reason"], r["customer_id"]) for r in audit(env)[-3:]} == \
        {("voice_verify", "refused", "no match", None)}


def test_three_failed_attempts_block_the_call(env):
    for _ in range(MAX_VOICE_ATTEMPTS):
        voice(env, "C1001", unit(1))
    r = voice(env, "C1001", unit(0))
    assert r.status_code == 403 and "too many attempts" in r.json()["detail"]


def test_attempt_count_survives_a_restart(tmp_path, env):
    voice(env, "C1001", unit(1))
    voice(env, "C1001", unit(1))
    app2 = create_app(dispatcher=NoDispatch(), audit_path=str(tmp_path / "a.jsonl"), state_db=str(tmp_path / "a.db"),
                      voiceprints=env.vp, dob_pepper=PEPPER)
    assert app2.state.calls[env.id]["voice_attempts"] == 2


def lock_customer(env):
    for _ in range(MAX_VOICE_FAILURES):
        e = second_call(env)
        voice(e, "C1001", unit(1))
    return e


def test_five_failures_lock_voice_across_calls_but_not_keypad(env):
    lock_customer(env)
    fresh = second_call(env)
    r = voice(fresh, "C1001", unit(0))  # the right voice, locked: the same answer a wrong probe gets
    assert r.status_code == 200 and r.json() == {"verified": False, "attempts_left": 2}
    assert audit(fresh)[-1]["reason"] == "no match"
    assert keypad(fresh).status_code == 200


def test_keypad_success_clears_the_voice_lock(env):
    lock_customer(env)
    assert keypad(second_call(env)).status_code == 200
    assert voice(second_call(env), "C1001", unit(0)).json() == {"verified": True}


def test_voice_lock_lapses_after_the_window(tmp_path):
    clock = Clock()
    env = make_env(tmp_path, clock=clock)
    lock_customer(env)
    clock.t += 899
    assert voice(second_call(env), "C1001", unit(0)).json()["verified"] is False
    clock.t += 2
    assert voice(second_call(env), "C1001", unit(0)).json() == {"verified": True}


def test_failures_inside_the_window_do_not_restart_it(tmp_path):
    clock = Clock()
    env = make_env(tmp_path, clock=clock)
    for i in range(MAX_VOICE_FAILURES):
        voice(second_call(env), "C1001", unit(1))
        clock.t += 100  # failures 300 s apart in total; the window runs from the first
    clock.t = 1000 + 900
    assert voice(second_call(env), "C1001", unit(0)).json() == {"verified": True}


def test_success_resets_failure_count(env):
    for _ in range(MAX_VOICE_FAILURES - 1):
        voice(second_call(env), "C1001", unit(1))
    assert voice(second_call(env), "C1001", unit(0)).json() == {"verified": True}
    for _ in range(MAX_VOICE_FAILURES - 1):
        voice(second_call(env), "C1001", unit(1))
    assert voice(second_call(env), "C1001", unit(0)).json() == {"verified": True}


@pytest.mark.parametrize("bad", [[0.1] * 255, [0.0] * 256, ["x"] * 256, None])
def test_bad_embedding_rejected(env, bad):
    assert post_voice(env, "C1001", bad).status_code == 422


def test_infinite_embedding_rejected(env):  # Python's encoder refuses inf, so send the JSON text a client could
    r = env.c.post(f"/calls/{env.id}/voice/verify", content=b'{"customer_id":"C1001","embedding":[' + b",".join([b"1e999"] * 256) + b"]}",
                   headers={**env.auth, "content-type": "application/json"})
    assert r.status_code == 422


def test_bad_customer_id_rejected(env):
    assert post_voice(env, "c1001", [0.1] * 256).status_code == 422
    assert post_voice(env, "C١٠٠١", [0.1] * 256).status_code == 422


def test_a_customer_gone_mid_call_answers_dob_unavailable_not_500(voiced):
    with voiced.app.state.lock, voiced.app.state.store.tx():
        voiced.app.state.bank.execute("DELETE FROM customers WHERE id='C1001'")
    r = dob(voiced, DOB)
    assert r.status_code == 200 and r.json()["verified"] is False


def test_validation_error_never_echoes_input(voiced):
    r = dob(voiced, "1988-03-14x")
    assert r.status_code == 422 and r.json() == {"detail": "invalid request"} and "1988" not in r.text


def test_a_different_customer_on_a_verified_call_is_refused(voiced):
    assert voice(voiced, "C1002", unit(0)).status_code == 409


def test_body_caps(env):
    url = f"/calls/{env.id}/voice/verify"
    big = b" " * 70000
    assert env.c.post(url, content=big, headers=env.auth).status_code == 413
    assert env.c.post(url, content=iter([b" " * 1000] * 70), headers=env.auth).status_code == 413  # chunked, no Content-Length
    body = json.dumps({"customer_id": "C1001", "embedding": [0.123456789012] * 256}).encode()
    assert 4096 < len(body) < 65536
    assert env.c.post(url, content=body, headers={**env.auth, "content-type": "application/json"}).status_code == 200
    # the cap for every other route is unchanged
    assert env.c.post(f"/calls/{env.id}/dob", content=b" " * 5000, headers=env.auth).status_code == 413
    assert env.c.post(f"/calls/{env.id}/dob", content=iter([b" " * 1000] * 5), headers=env.auth).status_code == 413


def test_voice_endpoints_need_the_worker_token(env):
    bad = {"Authorization": "Bearer nope"}
    assert env.c.post(f"/calls/{env.id}/voice/verify", json={"customer_id": "C1001", "embedding": [0.1] * 256}, headers=bad).status_code == 403
    assert env.c.post(f"/calls/{env.id}/dob", json={"dob": DOB}, headers=bad).status_code == 403
    assert env.c.post(f"/calls/{env.id}/reset_verification", headers=bad).status_code == 403
    assert env.c.delete(f"/calls/{env.id}/voiceprint", headers=bad).status_code == 403


def test_call_ended_refuses_voice(env):
    env.c.post(f"/calls/{env.id}/end", headers=env.auth)
    assert voice(env, "C1001", unit(0)).status_code == 409


# ---- the template store ----

def test_voiceprint_not_in_bank_db(tmp_path):
    t = np.random.default_rng(3).normal(size=EMBEDDING_DIM)
    env = make_env(tmp_path, VoicePrints({"C1001": t}))
    dump = statedb.rows_text(env.app.state.bank)
    assert str(float(t[0]))[:7] not in dump and str(float(t[1] / np.linalg.norm(t)))[:7] not in dump


def test_seed_loaded_from_env_and_refused_without_key(tmp_path, monkeypatch, caplog):
    key = tmp_path / "key"
    key.write_bytes(b"k" * 32)
    key.chmod(0o600)
    seed = tmp_path / "seed.bin"
    VoicePrints({"C1001": unit(0)}).save(seed, b"k" * 32)
    monkeypatch.setenv("VOICEPRINT_SEED", str(seed))
    monkeypatch.setenv("VOICEPRINT_KEY_FILE", str(key))
    e = make_env(tmp_path, voiceprints=None)
    assert voice(e, "C1001", unit(0)).json() == {"verified": True}
    monkeypatch.delenv("VOICEPRINT_KEY_FILE")
    with caplog.at_level(logging.ERROR):
        e = make_env(tmp_path, voiceprints=None, name="b")
    assert "voiceprint seed refused: ValueError" in caplog.text
    assert voice(e, "C1001", unit(0)).json()["verified"] is False  # failed closed: nobody is enrolled


def test_threshold_outside_zero_one_refused(tmp_path):
    for bad in (0, 1, -0.1, 1.5):
        with pytest.raises(ValueError):
            make_env(tmp_path, threshold=bad)


def yes(e, scope="voice"):
    """The caller's spoken yes, recorded the way the worker's ConfirmedAction does before a forget."""
    assert e.c.post(f"/calls/{e.id}/forget/confirm", json={"scope": scope}, headers=e.auth).status_code == 200


def test_forget_voiceprint_deletes_memory_and_file(tmp_path):
    key = tmp_path / "key"
    key.write_bytes(b"k" * 32)
    key.chmod(0o600)
    seed = tmp_path / "seed.bin"
    VoicePrints({"C1001": unit(0), "C1002": unit(1)}).save(seed, b"k" * 32)
    env = make_env(tmp_path, VoicePrints.load(seed, key))
    assert voice(env, "C1001", unit(0)).json() == {"verified": True}
    assert dob(env, DOB).json() == {"verified": True}
    yes(env)
    assert env.c.delete(f"/calls/{env.id}/voiceprint", headers=env.auth).json() == {"deleted": True}
    assert voice(second_call(env), "C1001", unit(0)).json()["verified"] is False
    again = VoicePrints.load(seed, key)
    assert not again.has("C1001") and again.has("C1002") and oct(seed.stat().st_mode & 0o777) == "0o600"
    yes(env)
    assert env.c.delete(f"/calls/{env.id}/voiceprint", headers=env.auth).json() == {"deleted": False}


def test_forget_needs_strong_tier(voiced):
    r = voiced.c.delete(f"/calls/{voiced.id}/voiceprint", headers=voiced.auth)
    assert r.status_code == 403 and "tier too low" in r.json()["detail"]
    assert voiced.vp.has("C1001")


# ---- date of birth ----

def test_dob_correct_sets_strong(voiced):
    assert dob(voiced, DOB).json() == {"verified": True} and record(voiced)["tier"] == "strong_verified"
    assert audit(voiced)[-1]["action"] == "dob_verify" and audit(voiced)[-1]["outcome"] == "allowed"


def test_dob_before_voice_refused(env):
    r = dob(env, DOB)
    assert r.status_code == 403 and "tier too low" in r.json()["detail"]


def test_wrong_dob_counts_and_locks_after_three(voiced):
    assert [dob(voiced, WRONG_DOB).json() for _ in range(3)] == [{"verified": False, "attempts_left": n} for n in (2, 1, 0)]
    r = dob(voiced, DOB)
    assert r.status_code == 403 and "date of birth locked" in r.json()["detail"]
    assert audit(voiced)[-2]["reason"] == "no match"


def test_dob_failures_do_not_lock_the_keypad(voiced):
    for _ in range(3):
        dob(voiced, WRONG_DOB)
    assert keypad(second_call(voiced)).status_code == 200


def _lock_dob(env):
    """3 wrong dates on this call, 2 on another: the fifth inside 24 h locks the customer."""
    voice(env, "C1001", unit(0))
    for _ in range(3):
        dob(env, WRONG_DOB)
    other = second_call(env)
    voice(other, "C1001", unit(0))
    dob(other, WRONG_DOB)
    assert dob(other, WRONG_DOB).json() == {"verified": False, "attempts_left": 0}
    return other


def test_five_wrong_dates_in_24_hours_lock_the_customer_and_nothing_lapses(tmp_path):
    clock = Clock()
    env = make_env(tmp_path, clock=clock)
    other = _lock_dob(env)
    assert dob(other, DOB).status_code == 403
    assert json.loads(env.c.get(f"/calls/{other.id}/record", headers=other.auth).text)["dob_locked"] is True
    clock.t += 30 * 86400  # no decay
    third = second_call(env)
    voice(third, "C1001", unit(0))
    assert dob(third, DOB).status_code == 403


def test_wrong_dates_older_than_24_hours_do_not_count(tmp_path):
    env = make_env(tmp_path)
    voice(env, "C1001", unit(0))
    for _ in range(3):
        dob(env, WRONG_DOB)
    with env.app.state.lock, env.app.state.store.tx():
        env.app.state.bank.execute("UPDATE dob_failure_log SET at = at - 90000")  # a day and an hour ago
    other = second_call(env)
    voice(other, "C1001", unit(0))
    assert dob(other, WRONG_DOB).json() == {"verified": False, "attempts_left": 2}


def test_staff_unlock_clears_the_lock_and_is_audited(tmp_path):
    env = make_env(tmp_path)
    other = _lock_dob(env)
    assert env.c.post("/admin/customers/C1001/dob_unlock", headers=STAFF).status_code == 403  # no peer: no stand-in for retention
    staff = TestClient(Peer(env.app, "retention"), base_url=ORIGIN, headers={"Origin": ORIGIN, **STAFF})
    r = staff.post("/admin/customers/C1001/dob_unlock")
    assert r.status_code == 200 and r.json() == {"unlocked": True}
    assert any(row["action"] == "dob_unlock" and row["outcome"] == "allowed" for row in audit(env))
    third = second_call(env)
    voice(third, "C1001", unit(0))
    assert dob(third, DOB).json() == {"verified": True}
    assert staff.post("/admin/customers/C1001/dob_unlock").json() == {"unlocked": False}


def test_no_dob_in_plain_text_in_bank(env):
    dump = statedb.rows_text(env.app.state.bank)
    assert scan({"bank": dump}, dob_patterns(DEMO_DOBS["C1001"])) == {}
    assert env.app.state.bank.execute("SELECT dob_hash FROM customers WHERE id='C1001'").fetchone()[0] is not None


def test_dob_hash_depends_on_pepper():
    assert _dob_hash("1988-03-14", b"s" * 16, "a" * 32) != _dob_hash("1988-03-14", b"s" * 16, "b" * 32)


def test_short_pepper_refused_and_none_allowed(tmp_path):
    with pytest.raises(ValueError, match="DOB_PEPPER must be at least 32 characters"):
        make_env(tmp_path, pepper="p" * 31)
    make_env(tmp_path, pepper=None, name="n")


def test_without_a_pepper_dob_refuses_closed_in_the_wrong_date_shape(tmp_path):
    env = make_env(tmp_path, pepper=None)
    assert env.app.state.bank.execute("SELECT COUNT(dob_hash) FROM customers").fetchone() == (0,)
    voice(env, "C1001", unit(0))
    r = dob(env, DOB)
    assert r.status_code == 200 and r.json() == {"verified": False, "attempts_left": 3}
    assert audit(env)[-1]["reason"] == "date of birth unavailable" and record(env)["tier"] == "voice_verified"


def test_a_later_start_with_a_pepper_fills_missing_hashes(tmp_path):
    make_env(tmp_path, pepper=None)
    env = make_env(tmp_path, pepper=PEPPER)
    assert env.app.state.bank.execute("SELECT COUNT(dob_hash) FROM customers").fetchone() == (2,)
    first = env.app.state.bank.execute("SELECT dob_hash FROM customers ORDER BY id").fetchall()
    env2 = make_env(tmp_path, pepper=PEPPER)  # a third start changes nothing
    assert env2.app.state.bank.execute("SELECT dob_hash FROM customers ORDER BY id").fetchall() == first


# ---- migration of an old file ----

OLD_SCHEMA = [
    "CREATE TABLE customers(id TEXT PRIMARY KEY, salt BLOB, pin_hash BLOB, failures INT DEFAULT 0)",
    "CREATE TABLE cards(card_id TEXT PRIMARY KEY, customer_id TEXT, last4 TEXT, kind TEXT, status TEXT)",
    """CREATE TABLE calls(id TEXT PRIMARY KEY, room TEXT, state TEXT, customer_id TEXT, keypad_hash TEXT, worker_hash TEXT,
    record TEXT, pending TEXT, pending_handoff TEXT, dispatches INT, agent_seen INT, caller_seen INT, created_at REAL)""",
]


@pytest.mark.sqlite_only("upgrade of a hand-built old .db file")
def test_old_schema_file_is_migrated_once(tmp_path):
    db = tmp_path / "old.db"
    con = sqlite3.connect(db)
    for stmt in OLD_SCHEMA:
        con.execute(stmt)
    con.execute("INSERT INTO customers VALUES('C1001', x'01', x'02', 2)")
    con.execute("INSERT INTO customers VALUES('C1002', x'03', x'04', 0)")
    con.execute("INSERT INTO cards VALUES('CARD-1001-A','C1001','1111','debit','active')")
    rec = json.dumps({"intent": "", "facts": {}, "done": [], "pending": [], "tier": "unverified", "active": "front_door",
                      "hops": 0, "summary": ""})
    con.execute("INSERT INTO calls VALUES('abc','call-abc','unverified',NULL,'kh','wh',?,NULL,NULL,1,0,0,1.0)", (rec,))
    con.commit()
    con.close()
    db.chmod(0o600)

    def open_app():
        return create_app(dispatcher=NoDispatch(), audit_path=str(tmp_path / "a.jsonl"), state_db=str(db), dob_pepper=PEPPER)

    app = open_app()
    b = app.state.bank
    cols = {r[1] for r in b.execute("PRAGMA table_info(customers)")}
    assert {"dob_salt", "dob_hash", "voice_failures", "dob_failures", "voice_failure_at", "dob_failure_at", "dob_locked_at"} <= cols
    assert "voice_attempts" in {r[1] for r in b.execute("PRAGMA table_info(calls)")}
    rows = b.execute("SELECT id,salt,pin_hash,failures,dob_salt,dob_hash,voice_failures FROM customers ORDER BY id").fetchall()
    assert rows[0][:4] == ("C1001", b"\x01", b"\x02", 2) and rows[1][:4] == ("C1002", b"\x03", b"\x04", 0)
    assert all(r[4] and r[5] and r[6] == 0 for r in rows)
    assert _dob_hash(DOB, rows[0][4], PEPPER) == rows[0][5]
    assert b.execute("SELECT COUNT(*) FROM cards").fetchone() == (1,)
    assert app.state.calls["abc"]["voice_attempts"] == 0
    before = b.execute("SELECT * FROM customers ORDER BY id").fetchall()
    assert open_app().state.bank.execute("SELECT * FROM customers ORDER BY id").fetchall() == before  # a second open is a no-op


# ---- logs, spans, audit ----

def test_embedding_absent_from_audit_spans_and_logs(tmp_path, mem, caplog):
    provider, exporter = mem
    env = make_env(tmp_path, tracer_provider=provider)
    emb = [0.123457, 0.234568, 0.345679, 0.456781, 0.567892, 0.678913] + [0.0] * 250
    with caplog.at_level(logging.DEBUG):
        post_voice(env, "C1001", emb)
    seen = json.dumps(audit(env)) + caplog.text + json.dumps(
        [[dict(s.attributes), [dict(e.attributes) for e in s.events]] for s in exporter.get_finished_spans()], default=str)
    assert not any(p in seen for p in ("0.123457", "0.234568", "0.345679", "123457", "234568"))


def test_dob_never_in_audit_record_spans_or_logs(tmp_path, mem, caplog):
    provider, exporter = mem
    env = make_env(tmp_path, tracer_provider=provider)
    voice(env, "C1001", unit(0))
    with caplog.at_level(logging.DEBUG):
        dob(env, WRONG_DOB)
        dob(env, DOB)
    spans = json.dumps([[dict(s.attributes), [dict(e.attributes) for e in s.events]] for s in exporter.get_finished_spans()], default=str)
    blobs = {"audit": env.audit_path.read_text(), "record": json.dumps(record(env)), "spans": spans, "log": caplog.text}
    assert scan(blobs, dob_patterns(DEMO_DOBS["C1001"], strict=True)) == {}
    assert WRONG_DOB not in "".join(blobs.values())
    assert PEPPER not in "".join(blobs.values())


def _routes(env):
    return [lambda h: env.c.post(f"/calls/{env.id}/voice/verify", json={"customer_id": "C1001", "embedding": [float(x) for x in unit(0)]}, headers=h),
            lambda h: env.c.post(f"/calls/{env.id}/dob", json={"dob": DOB}, headers=h),
            lambda h: env.c.post(f"/calls/{env.id}/reset_verification", headers=h)]


def test_verification_routes_need_the_callers_current_sid(env):
    token = {"Authorization": env.auth["Authorization"]}
    for call in _routes(env):
        assert call(token).status_code == 403  # no sid at all
    assert record(env)["tier"] == "unverified"
    # a new participant took the call: the first request with its sid drops the verification and is refused
    voice(env, "C1001", unit(0))
    assert record(env)["tier"] == "voice_verified"
    r = _routes(env)[0]({**token, "X-Caller-Sid": "PA_second"})
    assert r.status_code == 409 and r.json()["reverify"] is True
    assert env.app.state.calls[env.id]["record"].tier == "unverified" and env.app.state.calls[env.id]["state"] == "unverified"


def test_the_old_sid_cannot_verify_after_a_rejoin(env):
    env.c.post(f"/calls/{env.id}/caller_joined", json={"sid": "PA_second"}, headers={**env.auth, "X-Caller-Sid": "PA_second"})
    assert voice(env, "C1001", unit(0)).status_code == 409  # the first participant's sid is no longer the caller
    assert env.app.state.calls[env.id]["record"].tier == "unverified"


# ---- reset, hang-up, handoff ----

def test_reset_verification_returns_call_to_unverified(voiced):
    assert act(voiced, "list_cards").status_code in (200, 403)
    r = voiced.c.post(f"/calls/{voiced.id}/reset_verification", headers=voiced.auth)
    assert r.status_code == 200
    assert record(voiced)["tier"] == "unverified" and state(voiced) == {"state": "unverified", "tier": "unverified", "agent": "front_door"}
    assert act(voiced, "list_cards").status_code == 403


def test_reset_keeps_attempt_count(env):
    voice(env, "C1001", unit(1))
    voice(env, "C1001", unit(1))
    env.c.post(f"/calls/{env.id}/reset_verification", headers=env.auth)
    assert voice(env, "C1001", unit(1)).json() == {"verified": False, "attempts_left": 0}
    assert voice(env, "C1001", unit(0)).status_code == 403


def test_reset_refused_after_end(voiced):
    voiced.c.post(f"/calls/{voiced.id}/end", headers=voiced.auth)
    assert voiced.c.post(f"/calls/{voiced.id}/reset_verification", headers=voiced.auth).status_code == 409
    assert state(voiced) == {"state": "ended", "tier": "voice_verified", "customer_id": "C1001", "forget_ok": True,
                            "agent": "front_door", "episode": {"intent": "", "done": [], "pending": [], "hops": 0, "ended_reason": "closed"}}


def test_hangup_keeps_customer_for_save_at_close(voiced):
    voiced.c.post(f"/calls/{voiced.id}/end", headers=voiced.auth)
    assert state(voiced) == {"state": "ended", "tier": "voice_verified", "customer_id": "C1001", "forget_ok": True,
                            "agent": "front_door", "episode": {"intent": "", "done": [], "pending": [], "hops": 0, "ended_reason": "closed"}}


def test_handoff_refused_when_tier_too_low(env):
    r = handoff(env, "lost_card")
    assert r.status_code == 403 and "tier too low: needs strong_verified" in r.json()["detail"]
    assert record(env)["hops"] == 0
    voice(env, "C1001", unit(0))
    r = handoff(env, "lost_card")  # a voice match alone is still too low
    assert r.status_code == 403 and "tier too low: needs strong_verified" in r.json()["detail"]
    assert dob(env, DOB).json() == {"verified": True}
    assert handoff(env, "lost_card").json() == {"allowed": True}


def test_keypad_verified_caller_is_unaffected(env):
    assert keypad(env).status_code == 200 and record(env)["tier"] == "strong_verified"
    assert handoff(env, "lost_card").json() == {"allowed": True}
    env.c.post(f"/calls/{env.id}/joined", json={"agent": "lost_card"}, headers=env.auth)
    assert act(env, "list_cards").status_code == 200
    assert act(env, "request_freeze", "card-1").status_code == 200
    assert act(env, "confirm_freeze", "card-1").status_code == 200
    assert act(env, "freeze_card", "card-1").status_code == 200


def test_voice_alone_is_refused_every_action_while_lost_card_is_already_active(env):
    # the case the handoff refusal cannot cover: lost_card is the active agent, then the caller's tier falls to voice only
    assert keypad(env).status_code == 200 and handoff(env, "lost_card").json() == {"allowed": True}
    env.c.post(f"/calls/{env.id}/joined", json={"agent": "lost_card"}, headers=env.auth)
    env.app.state.calls[env.id]["record"].tier = "voice_verified"  # lost_card has no verify tool to get there by
    assert record(env)["active"] == "lost_card"
    for name in ("list_cards", "request_freeze", "confirm_freeze", "freeze_card"):
        r = act(env, name, "card-1")
        assert r.status_code == 403 and "tier too low" in r.json()["detail"], name
        assert "1111" not in r.text and "2222" not in r.text  # no last four reaches a voice-only caller


def test_handoff_to_front_door_never_needs_a_tier(env):
    from synapse.policy.calls import handoff_refusal
    from synapse.callmemory import CallMemory
    assert handoff_refusal({"state": "unverified"}, CallMemory(active="lost_card"), "front_door", 6, seeded.lost_card_view()) is None


# ---- identity table ----

def test_route_permissions_for_the_voice_routes():
    from synapse.tls.policies import CALLSTATE
    for key in ("POST /calls/{call_id}/voice/verify", "POST /calls/{call_id}/dob",
                "POST /calls/{call_id}/reset_verification", "DELETE /calls/{call_id}/voiceprint"):
        assert CALLSTATE[key] == AGENTS
    for key in ("forget", "dob_unlock", "pin_unlock"):  # retention, and the console's erasure (P33) and lock (P34) pages; the routes still check the staff token
        assert CALLSTATE[f"POST /admin/customers/{{customer_id}}/{key}"] == {"retention", "console"}, key
    assert CALLSTATE["GET /staff/customers/{customer_id}/locks"] == {"console"}  # staff only: never a customer route


def test_every_voice_route_has_a_policy_row(env):
    from synapse.tls.policies import CALLSTATE
    mine = {f"{m} {r.path}" for r in env.app.routes for m in getattr(r, "methods", ()) or ()
            if any(x in r.path for x in ("voice", "/dob", "reset_verification"))}
    assert mine and mine <= CALLSTATE.keys()


# ---- voice alone never reaches a bank action ----

BANK_STATE_CHANGING = {"request_freeze", "confirm_freeze", "freeze_card"}


def test_voice_alone_tier_vs_bank_actions(voiced):
    """A voice match alone (voice_verified) is refused for the handoff to lost_card and for all four bank actions."""
    r = handoff(voiced, "lost_card")
    assert r.status_code == 403 and "tier too low: needs strong_verified" in r.json()["detail"]
    got = {"list_cards": act(voiced, "list_cards").status_code,
           "request_freeze": act(voiced, "request_freeze", "card-1").status_code,
           "confirm_freeze": act(voiced, "confirm_freeze", "card-1").status_code,
           "freeze_card": act(voiced, "freeze_card", "card-1").status_code}
    assert got == {"list_cards": 403, "request_freeze": 403, "confirm_freeze": 403, "freeze_card": 403}
    assert seeded.lost_card_view().entry_tier("lost_card") == "strong_verified"


def test_voice_alone_cannot_change_bank_state():
    """Owner requirement: a voice match alone cannot reach a tier that allows a bank action."""
    view = seeded.lost_card_view()
    exposed = {a for a in view.allowed_actions("lost_card") if meets_tier("voice_verified", view.action_tier("lost_card", a))} & BANK_STATE_CHANGING
    assert not exposed, f"voice_verified alone can run: {sorted(exposed)}"


# ---- sid and staff credential on the destructive and unlock routes ----

def _strong(env):
    voice(env, "C1001", unit(0))
    assert dob(env, DOB).json() == {"verified": True}


def test_voiceprint_delete_needs_the_callers_current_sid(env):
    _strong(env)
    token = {"Authorization": env.auth["Authorization"]}
    assert env.c.delete(f"/calls/{env.id}/voiceprint", headers=token).status_code == 403
    r = env.c.delete(f"/calls/{env.id}/voiceprint", headers={**token, "X-Caller-Sid": "PA_second"})
    assert r.status_code == 409 and r.json()["reverify"] is True
    assert env.vp.has("C1001")


def test_voiceprint_delete_refused_on_an_ended_call(env):
    _strong(env)
    env.c.post(f"/calls/{env.id}/end", headers=env.auth)
    assert env.c.delete(f"/calls/{env.id}/voiceprint", headers=env.auth).status_code == 409
    assert env.vp.has("C1001")


def test_dob_needs_the_callers_current_sid(env):
    voice(env, "C1001", unit(0))
    token = {"Authorization": env.auth["Authorization"]}
    assert env.c.post(f"/calls/{env.id}/dob", json={"dob": DOB}, headers=token).status_code == 403
    r = env.c.post(f"/calls/{env.id}/dob", json={"dob": DOB}, headers={**token, "X-Caller-Sid": "PA_second"})
    assert r.status_code == 409 and r.json()["reverify"] is True
    assert env.app.state.calls[env.id]["record"].tier == "unverified"


def test_dob_unlock_needs_the_staff_token(env):
    _lock_dob(env)
    staff = TestClient(Peer(env.app, "retention"), base_url=ORIGIN, headers={"Origin": ORIGIN})
    for h in ({}, {"X-Staff-Token": "x" * 40}):  # the retention peer still needs the credential: the handler checks it
        assert staff.post("/admin/customers/C1001/dob_unlock", headers=h).status_code == 403
    assert env.c.post("/admin/customers/C1001/dob_unlock", headers=STAFF).status_code == 403  # plain HTTP, no peer: the decider
    assert staff.post("/admin/customers/C1001/dob_unlock", headers=STAFF).json() == {"unlocked": True}


# ---- the keypad (PIN) lock: it ends 24 h after the last wrong PIN, or by a staff unlock ----

class Wall:
    """The injected wall clock: the PIN lock is stored in the bank file and outlives a restart."""

    def __init__(self):
        self.t = 1_800_000_000.0

    def __call__(self):
        return self.t


def pin(env, p="4821"):
    """One keypad attempt on a fresh call (the per-call miss count and its escalation stay out of the way)."""
    return keypad(second_call(env), pin=p)


def pin_env(tmp_path, **kw):
    w = Wall()
    return make_env(tmp_path, wall_clock=w, **kw), w


def staff_as(env, peer):
    user = {"X-Staff-Id": "sup-0002"} if peer == "console" else {}  # the console names its supervisor on an unlock
    return TestClient(Peer(env.app, peer), base_url=ORIGIN, headers={"Origin": ORIGIN, **STAFF, **user})


def pin_row(env):
    return env.app.state.bank.execute("SELECT failures, pin_failure_at FROM customers WHERE id='C1001'").fetchone()


def test_three_wrong_pins_lock_and_the_right_pin_stays_refused(tmp_path):
    env, w = pin_env(tmp_path)
    for _ in range(3):
        assert pin(env, "0000").status_code == 401
    r = pin(env)
    assert (r.status_code, r.json()) == (401, {"detail": "verification failed"})
    assert pin_row(env) == (3, w.t)


def test_the_pin_lock_ends_24_h_after_the_last_miss_not_the_first(tmp_path):
    from synapse.callstate.app import PIN_LOCK_DECAY
    env, w = pin_env(tmp_path)
    pin(env, "0000")
    w.t += 3600
    pin(env, "0000")
    w.t += 3600
    pin(env, "0000")
    last = w.t
    w.t = last + PIN_LOCK_DECAY / 2
    assert pin(env).status_code == 401  # a try while locked checks no PIN and does not move the lock on
    assert pin_row(env) == (3, last)
    w.t = last + PIN_LOCK_DECAY - 1
    assert pin(env).status_code == 401
    w.t = last + PIN_LOCK_DECAY
    assert pin(env).status_code == 200
    assert pin_row(env) == (0, None)


def test_two_misses_yesterday_and_one_today_do_not_lock_and_counting_starts_again(tmp_path):
    env, w = pin_env(tmp_path)
    pin(env, "0000")
    pin(env, "0000")
    w.t += 86400
    assert pin(env, "0000").status_code == 401
    assert pin_row(env) == (1, w.t)  # the two old misses lapsed: this is the first again
    pin(env, "0000")
    assert pin(env).status_code == 200
    w.t += 60
    for _ in range(3):
        pin(env, "0000")
    assert pin(env).status_code == 401  # three fresh misses lock again


def test_a_decayed_lock_then_a_wrong_pin_answers_and_costs_like_any_wrong_pin(tmp_path, monkeypatch):
    import synapse.callstate.app as cs
    env, w = pin_env(tmp_path)
    for _ in range(3):
        pin(env, "0000")
    wrong = pin(env, "1234")
    w.t += 86400
    n = []
    real = cs._scrypt
    monkeypatch.setattr(cs, "_scrypt", lambda *a: (n.append(1), real(*a))[1])
    r = pin(env, "1234")
    assert (r.status_code, r.json(), len(n)) == (wrong.status_code, wrong.json(), 1)
    assert pin_row(env) == (1, w.t)


def test_a_lock_from_before_the_column_stays_then_ends_24_h_after_the_migration(tmp_path):
    env, w = pin_env(tmp_path)
    bank = env.app.state.bank
    bank.execute("ALTER TABLE customers DROP COLUMN pin_failure_at") if "pin_failure_at" in {
        *pgconn.columns(bank, "customers")} else None
    with env.app.state.lock, env.app.state.store.tx():
        bank.execute("UPDATE customers SET failures=3 WHERE id='C1001'")
        bank.execute("UPDATE customers SET failures=1 WHERE id='C1002'")
    w.t += 5000  # the deploy
    again = make_env(tmp_path, wall_clock=w)  # a restart on the same bank file runs the migration
    assert again.app.state.bank.execute("SELECT id, failures, pin_failure_at FROM customers WHERE failures>0 ORDER BY id").fetchall() == [
        ("C1001", 3, w.t), ("C1002", 1, w.t)]  # the old lock and the old miss count from the migration
    deploy = w.t
    import synapse.callstate.app as cs
    cs._migrate(again.app.state.bank, PEPPER, now=deploy + 99)  # idempotent: a second start moves nothing
    assert pin_row(again) == (3, deploy)
    w.t = deploy + 86399
    assert pin(again).status_code == 401
    w.t = deploy + 86400
    assert pin(again).status_code == 200


def test_pin_unlock_lifts_the_lock_and_the_right_pin_then_verifies(tmp_path):
    env, w = pin_env(tmp_path)
    for _ in range(3):
        pin(env, "0000")
    for peer in ("retention", "console"):
        assert staff_as(env, peer).post("/admin/customers/C1001/pin_unlock").json() == {"unlocked": peer == "retention"}
    assert pin_row(env) == (0, None)
    assert pin(env).status_code == 200
    rows = [r for r in audit(env) if r["action"] == "pin_unlock"]
    assert [(r["outcome"], r["reason"], r["actor"]) for r in rows] == [
        ("allowed", "unlocked", "retention"), ("refused", "was not locked", "console")]


def test_pin_unlock_of_an_unknown_a_not_locked_or_a_decayed_customer_answers_alike_and_changes_nothing(tmp_path):
    env, w = pin_env(tmp_path)
    console = staff_as(env, "console")
    pin(env, "0000")
    pin(env, "0000")
    before = pin_row(env)
    a = console.post("/admin/customers/C1001/pin_unlock")
    b = console.post("/admin/customers/C9999/pin_unlock")
    assert (a.status_code, a.json()) == (b.status_code, b.json()) == (200, {"unlocked": False})
    assert pin_row(env) == before  # a refused unlock does not reset two misses
    pin(env, "0000")
    w.t += 86400
    assert console.post("/admin/customers/C1001/pin_unlock").json() == {"unlocked": False}  # the lock already ended
    rows = [(r["outcome"], r["reason"], r["customer_id"], r.get("customer_class")) for r in audit(env) if r["action"] == "pin_unlock"]
    ref = refs.ref_of(env.app.state.bank, "C1001")
    assert rows == [("refused", "was not locked", ref, None), ("refused", "was not locked", None, "unknown"),
                    ("refused", "was not locked", ref, None)]  # a typed id: its opaque ref, or nothing when no customer has it
    assert "C9999" not in env.audit_path.read_text()


def test_pin_unlock_touches_only_the_pin_lock_and_dob_unlock_only_the_dob_lock(tmp_path):
    env, w = pin_env(tmp_path)
    _lock_dob(env)
    for _ in range(3):
        pin(env, "0000")
    bank = env.app.state.bank
    with env.app.state.lock, env.app.state.store.tx():
        bank.execute("UPDATE customers SET voice_failures=2, voice_failure_at=7 WHERE id='C1001'")
        bank.execute("UPDATE cards SET status='frozen' WHERE card_id='CARD-1001-A'")

    def other_state():
        return (bank.execute("SELECT dob_failures, dob_failure_at, dob_locked_at, voice_failures, voice_failure_at, contact, dob_hash "
                             "FROM customers WHERE id='C1001'").fetchone(),
                bank.execute("SELECT * FROM dob_failure_log ORDER BY at").fetchall(),
                bank.execute("SELECT * FROM voice_consent").fetchall(), bank.execute("SELECT * FROM voice_optout").fetchall(),
                bank.execute("SELECT * FROM cards ORDER BY card_id").fetchall(), env.vp.has("C1001"))
    before = other_state()
    console = staff_as(env, "console")
    assert console.post("/admin/customers/C1001/pin_unlock").json() == {"unlocked": True}
    assert other_state() == before
    assert console.get("/staff/customers/C1001/locks").json() == {"pin_locked": False, "dob_locked": True}
    for _ in range(3):
        pin(env, "0000")
    assert console.post("/admin/customers/C1001/dob_unlock").json() == {"unlocked": True}
    assert pin_row(env) == (3, w.t)  # the dob unlock left the PIN lock
    assert console.get("/staff/customers/C1001/locks").json() == {"pin_locked": True, "dob_locked": False}


def test_locks_reports_each_lock_and_false_for_an_unknown_id(tmp_path):
    env, w = pin_env(tmp_path)
    console = staff_as(env, "console")
    assert console.get("/staff/customers/C1001/locks").json() == {"pin_locked": False, "dob_locked": False}
    for _ in range(3):
        pin(env, "0000")
    assert console.get("/staff/customers/C1001/locks").json() == {"pin_locked": True, "dob_locked": False}
    _lock_dob(env)
    assert console.get("/staff/customers/C1001/locks").json() == {"pin_locked": True, "dob_locked": True}
    assert console.get("/staff/customers/C9999/locks").json() == {"pin_locked": False, "dob_locked": False}
    w.t += 86400
    assert console.get("/staff/customers/C1001/locks").json() == {"pin_locked": False, "dob_locked": True}  # decayed, not yet written back
    assert not [r for r in audit(env) if "lock" in r["action"] and r["action"] != "dob_locked"]  # a read writes no row
    assert console.get("/staff/customers/C1001/locks", headers={"X-Staff-Token": "x" * 40}).status_code == 403
    assert console.get("/staff/customers/1001/locks").status_code == 422


def test_pin_unlock_needs_a_staff_peer_and_the_staff_token(tmp_path):
    env, w = pin_env(tmp_path)
    for _ in range(3):
        pin(env, "0000")
    for peer in ("agent", "memory", "browser", "e2e"):
        assert staff_as(env, peer).post("/admin/customers/C1001/pin_unlock").status_code == 403, peer
    assert env.c.post("/admin/customers/C1001/pin_unlock", headers=STAFF).status_code == 403  # no peer: no stand-in for retention
    console = TestClient(Peer(env.app, "console"), base_url=ORIGIN, headers={"Origin": ORIGIN})
    for h in ({}, {"X-Staff-Token": "x" * 40}):
        assert console.post("/admin/customers/C1001/pin_unlock", headers=h).status_code == 403
    assert pin_row(env)[0] == 3
    assert staff_as(env, "console").post("/admin/customers/C1001/pin_unlock").json() == {"unlocked": True}


def test_no_pin_card_digits_or_date_in_any_lock_audit_row(tmp_path):
    env, w = pin_env(tmp_path)
    _lock_dob(env)
    for p in ("0000", "9876", "5555"):
        pin(env, p)
    console = staff_as(env, "console")
    console.get("/staff/customers/C1001/locks")
    console.post("/admin/customers/C1001/pin_unlock")
    console.post("/admin/customers/C1001/dob_unlock")
    pin(env)
    rows = [{k: v for k, v in r.items() if k not in ("ts", "call_id", "trace_id")} for r in audit(env)]  # random ids may hold any digits
    assert any(r["action"] == "pin_unlock" for r in rows)
    text = json.dumps(rows)
    for secret in ("4821", "0000", "9876", "5555", "1111", DOB, WRONG_DOB, STAFF["X-Staff-Token"]):
        assert secret not in text, secret
