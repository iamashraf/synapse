"""Refused verification and hand-off attempts read from call-state's audit file: time, act, outcome and a call tail only."""
import json

import pytest

from synapse.callstate import refusals
from synapse.callstate.refusals import REFUSAL_ACTIONS, read_call_refusals, read_refusals

A, B = "a" * 26 + "0123ab", "b" * 26 + "cdef09"


def rows(tmp_path, *rs, tail=""):
    p = tmp_path / "audit.jsonl"
    p.write_text("".join(json.dumps(r) + "\n" for r in rs) + tail)
    return p


def row(action="chat_verify_start", outcome="refused", call_id=A, ts="2026-11-22T10:01:02+00:00", **kw):
    return {"ts": ts, "call_id": call_id, "customer_id": None, "action": action, "outcome": outcome, "reason": "no match", **kw}


def test_the_action_set():
    assert REFUSAL_ACTIONS == ("chat_verify_start", "otp_verify", "dob_verify", "verify", "voice_verify", "handoff", "tool_refused", "guard_lock")


RAW = [a for a in REFUSAL_ACTIONS if a != "guard_lock"]  # guard_lock is a name that leaves, read from the lock row below


@pytest.mark.parametrize("action", RAW)
def test_each_allowlisted_refusal_is_present(tmp_path, action):
    p = rows(tmp_path, row(action))
    assert read_call_refusals(p, A)["items"] == [{"at": "2026-11-22T10:01:02Z", "action": action, "outcome": "refused"}]
    assert read_refusals(p, 100)["items"] == [{"at": "2026-11-22T10:01:02Z", "call_ref": "0123ab", "action": action, "outcome": "refused"}]


@pytest.mark.parametrize("action,outcome", [("chat_verify_start", "allowed"), ("handoff", "expired"), ("freeze_card", "refused"),
                                            ("joined", "refused"), ("chat_verify_code", "refused"), ("forget_me", "refused"),
                                            ("voice_login", "refused")])
def test_other_rows_are_absent(tmp_path, action, outcome):
    p = rows(tmp_path, row(action, outcome))
    assert read_call_refusals(p, A)["items"] == [] and read_refusals(p, 100)["items"] == []


def lock_row(**kw):
    # what call-state writes when the guard's text screen locks a call (app.py guard_flag): no caller text in it
    return row("guard_flag", "allowed", reason="guard lock engaged", customer_id="C0001", **kw)


def test_the_guard_lock_is_a_row(tmp_path):
    p = rows(tmp_path, lock_row())
    assert read_call_refusals(p, A)["items"] == [{"at": "2026-11-22T10:01:02Z", "action": "guard_lock", "outcome": "refused"}]
    assert read_refusals(p, 100)["items"] == [{"at": "2026-11-22T10:01:02Z", "call_ref": "0123ab", "action": "guard_lock", "outcome": "refused"}]
    text = json.dumps([read_call_refusals(p, A), read_refusals(p, 100)])
    assert "C0001" not in text and "guard lock engaged" not in text and "guard_flag" not in text


@pytest.mark.parametrize("action,outcome,reason", [("guard_flag", "allowed", "guard escalation requested"),
                                                   ("guard_flag", "allowed", "guard escalation not queued"),
                                                   ("guard_flag", "refused", "guard lock engaged"),
                                                   ("guard_lock", "refused", "no match")])
def test_other_guard_rows_are_absent(tmp_path, action, outcome, reason):
    p = rows(tmp_path, row(action, outcome, reason=reason))
    assert read_call_refusals(p, A)["items"] == [] and read_refusals(p, 100)["items"] == []


def test_never_leaks(tmp_path):
    p = rows(tmp_path, row(customer_id="C0001", reason="no match", agent="lost_card", trace_id="7" * 32, step="s-verify-9",
                           size=987654, suppressed="SUPPRESSED-X", card_id="CARD-0001-A", admitted_by="staff-ann"))
    one, every = read_call_refusals(p, A), read_refusals(p, 100)
    assert one["items"] and every["items"]
    assert all(set(i) == {"at", "action", "outcome"} for i in one["items"])
    assert all(set(i) == {"at", "call_ref", "action", "outcome"} for i in every["items"])
    for out in (one, every):
        text = json.dumps(out)
        assert not any(s in text for s in ("C0001", "no match", "lost_card", "7" * 32, "s-verify-9", "987654", "SUPPRESSED-X", "CARD-0001-A",
                                          "staff-ann", A))
    assert every["items"][0]["call_ref"] == "0123ab"


def test_per_call_only_this_call(tmp_path):
    p = rows(tmp_path, row(call_id=B), row(call_id=None), row("verify"))
    assert [i["action"] for i in read_call_refusals(p, A)["items"]] == ["verify"]


def test_cross_call_newest_first_and_limit(tmp_path):
    p = rows(tmp_path, row("verify", call_id=A), row("otp_verify", call_id=B), row("handoff", call_id=A))
    assert read_refusals(p, 100)["items"] == [
        {"at": "2026-11-22T10:01:02Z", "call_ref": "0123ab", "action": "handoff", "outcome": "refused"},
        {"at": "2026-11-22T10:01:02Z", "call_ref": "cdef09", "action": "otp_verify", "outcome": "refused"},
        {"at": "2026-11-22T10:01:02Z", "call_ref": "0123ab", "action": "verify", "outcome": "refused"}]
    assert [i["action"] for i in read_refusals(p, 2)["items"]] == ["handoff", "otp_verify"]


def test_rows_without_a_call_id_are_skipped(tmp_path):
    bad = (None, "", "c1", "A" * 32, "a" * 31, "a" * 33, "g" * 32, 12345, A + "\n")
    p = rows(tmp_path, *[row(call_id=c) for c in bad], {k: v for k, v in row().items() if k != "call_id"}, row("verify"))
    assert [i["action"] for i in read_refusals(p, 100)["items"]] == ["verify"]


def test_tail_cut_first_line_skipped(tmp_path, monkeypatch):
    # the first line in the tail is cut where its remainder still parses as a refusal: it must not be read
    hidden = json.dumps(row("handoff", call_id=B))
    p = rows(tmp_path, row("verify"), tail='{"pad": 1}' + hidden + "\n" + json.dumps(row("otp_verify")) + "\n")
    monkeypatch.setattr(refusals, "TAIL_BYTES", len(hidden) + 1 + len(json.dumps(row("otp_verify"))) + 1)
    assert [i["action"] for i in read_refusals(p, 100)["items"]] == ["otp_verify"]
    monkeypatch.setattr(refusals, "TAIL_BYTES", 10**9)  # the whole file fits: the bad line is skipped as junk
    assert [i["action"] for i in read_refusals(p, 100)["items"]] == ["otp_verify", "verify"]


def test_tail_starting_on_a_line_boundary_keeps_that_line(tmp_path, monkeypatch):
    last = json.dumps(row("otp_verify")) + "\n"
    p = rows(tmp_path, row("verify"), row("otp_verify"))
    monkeypatch.setattr(refusals, "TAIL_BYTES", len(last))
    assert [i["action"] for i in read_refusals(p, 100)["items"]] == ["otp_verify"]


def test_bad_lines_skipped(tmp_path):
    p = rows(tmp_path, row(), tail='[1, 2]\n"x"\n{"ts": "2026')
    assert len(read_call_refusals(p, A)["items"]) == 1 and len(read_refusals(p, 100)["items"]) == 1


def test_missing_file_empty(tmp_path):
    assert read_call_refusals(tmp_path / "none", A) == {"items": [], "truncated": False}
    assert read_refusals(tmp_path / "none", 100) == {"items": []}


def test_time_is_utc_z(tmp_path):
    p = rows(tmp_path, row(ts="2026-11-22T11:01:02+01:00"), row(ts="garbage"))
    assert [i["at"] for i in read_call_refusals(p, A)["items"]] == ["2026-11-22T10:01:02Z", None]
    assert [i["at"] for i in read_refusals(p, 100)["items"]] == [None, "2026-11-22T10:01:02Z"]


def test_per_call_cap_truncates(tmp_path):
    p = rows(tmp_path, *[row(ts=f"2026-11-22T10:00:{i % 60:02d}+00:00") for i in range(150)])
    out = read_call_refusals(p, A)
    assert len(out["items"]) == 100 and out["truncated"] is True
    assert read_call_refusals(p, A, limit=150)["truncated"] is False


def test_refusals_through_create_app(tmp_path, monkeypatch):
    from tests.test_callstate_staff_wiring import STAFF, build
    from synapse.audit.keys import keygen
    from synapse.demo_secrets import DEMO_DOBS
    keygen(tmp_path / "keys")
    monkeypatch.setenv("AUDIT_KEY_DIR", str(tmp_path / "keys"))
    monkeypatch.setenv("AUDIT_DIR", str(tmp_path / "audit"))
    monkeypatch.setenv("SYNAPSE_CHAT_VERIFY", "1")
    monkeypatch.setenv("OTP_SENDER", "demo_phone")  # chat verify fails closed without a code sender
    app, c, _ = build(tmp_path, monkeypatch, dob_pepper="p" * 32)  # create_app takes the pepper; __main__ reads DOB_PEPPER_FILE
    try:
        j = c.post("/calls", json={"channel": "chat"}).json()
        cid, typed_id, typed_dob = j["call_id"], "C1001", "1999-01-01"
        assert typed_dob != DEMO_DOBS["C1001"].isoformat()
        r = c.post(f"/calls/{cid}/caller/chat/verify/start", json={"customer_id": typed_id, "dob": typed_dob},
                   headers={"X-Keypad-Token": j["keypad_token"]})
        assert r.json() == {"verified": False, "attempts_left": 2}
        h = {"X-Staff-Token": STAFF}
        one = c.get(f"/staff/calls/{cid}/refusals", headers=h)
        assert one.status_code == 200 and one.json()["items"] == [{"at": one.json()["items"][0]["at"], "action": "chat_verify_start", "outcome": "refused"}]
        every = c.get("/staff/refusals", headers=h)
        assert every.status_code == 200 and every.json()["items"][0]["call_ref"] == cid[-6:]
        for body in (one.text, every.text):
            assert typed_id not in body and typed_dob not in body and cid not in body
        assert app.state.chain.degraded is False
    finally:
        app.state.chain.close()
