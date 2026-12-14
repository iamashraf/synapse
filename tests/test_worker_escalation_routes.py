"""Worker-side escalation routes: escalate, long-poll directives, cancel. Authenticated with the call's worker token."""
import asyncio
import json
import subprocess
import threading
import time
from pathlib import Path

import httpx
import pytest

from tests.test_staff_escalation import STAFF, World


@pytest.fixture
def w(tmp_path, monkeypatch):
    return World(tmp_path, monkeypatch)


def call_of(w, ready=True):
    if ready:
        w.ready()  # with nobody signed in the escalation is unstaffed at once
    call = w.c.post("/calls").json()
    cid = call["call_id"]
    return cid, {"Authorization": f"Bearer {w.app.state.calls[cid]['worker_token']}"}


AID, DAY = "0123456789abcdef0123456789abcdef", "2025-01-31"
PASSAGE = {"passage_id": "p", "document": "d", "heading_path": "h", "effective_date": DAY, "text": "x" * 1200}


def att(**kw):
    """A valid knowledge attachment, as the knowledge worker sends it."""
    return {"question": "hello", "agent": "faq", "status": "replaced", "gate_score": 0.4, "cited": [],
            "passages": [], **kw}


def esc(w, cid, h, **kw):
    return w.c.post(f"/calls/{cid}/escalate", headers=h, json={"trigger": "caller_request", "reason": "asked_for_person", **kw})


def test_escalate_then_directives(w):
    cid, h = call_of(w)
    r = esc(w, cid, h, attachment=att(question="card 4111 1111 1111 1111 lost"))
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["mode"] == "waiting" and body["state"] in ("queued", "offered") and body["directives"]
    assert "4111 1111 1111 1111" not in str(w.app.state.escalation.store.open_escalation_of(cid).attachment)
    d = w.c.get(f"/calls/{cid}/directives", params={"after": 0, "wait": 0}, headers=h).json()
    assert d["mode"] == "waiting" and d["directives"][0]["seq"] == body["directives"][0]["seq"]
    assert w.c.get(f"/calls/{cid}/directives", params={"after": d["directives"][-1]["seq"]}, headers=h).json()["directives"] == []


def test_a_person_handoff_without_an_attachment_carries_a_coarse_tier_and_a_plain_summary(w):
    cid, h = call_of(w)
    assert esc(w, cid, h).status_code == 200
    w.app.state.escalation.tick()
    offer = w.c.get("/staff/escalations/offers", headers=w.h()).json()["offers"][0]
    assert offer["verification"] == "not verified" and offer["summary"] == "The caller asked for a person."
    cid2, h2 = call_of(w, ready=False)
    rec = w.app.state.calls[cid2]["record"]
    rec.tier = "strong_verified"
    rec.finish_pending("x", "froze credit card")
    assert esc(w, cid2, h2).status_code == 200
    stored = w.app.state.escalation.store.open_escalation_of(cid2).attachment
    assert stored == {"summary": "The caller asked for a person. A card was frozen on this call.", "verification": "verified: keypad"}


def test_long_poll_early_and_timeout(w, clock_bound):
    cid, h = call_of(w)
    t = time.monotonic()
    assert w.c.get(f"/calls/{cid}/directives", params={"wait": 1}, headers=h).json() == {"directives": [], "mode": "active"}
    assert time.monotonic() - t >= 0.9
    threading.Timer(0.5, lambda: w.app.state.escalation.trigger(cid, "front_door", "caller_request", "asked_for_person")).start()
    t = time.monotonic()
    d = w.c.get(f"/calls/{cid}/directives", params={"wait": 10}, headers=h).json()
    assert d["directives"]
    assert not clock_bound or time.monotonic() - t < 3


def test_long_poll_wakes_on_hand_back_mode_change(w, clock_bound):
    """R12 HandBack emits no directive; the poll must still return when the call's mode differs from the worker's known one."""
    cid, h = call_of(w)
    eid = esc(w, cid, h).json()["eid"]
    eng = w.app.state.escalation
    eng.tick()
    assert w.c.post(f"/staff/escalations/{eid}/accept", headers=w.h()).status_code == 200
    eng.track_seen(cid)
    assert eng.mode(cid) == "passive"
    last = w.c.get(f"/calls/{cid}/directives", params={"wait": 0}, headers=h).json()["directives"][-1]["seq"]
    threading.Timer(0.5, lambda: eng.hand_back(cid)).start()
    t = time.monotonic()
    d = w.c.get(f"/calls/{cid}/directives", params={"after": last, "wait": 10, "mode": "passive"}, headers=h).json()
    assert d["mode"] == "active"
    assert not clock_bound or time.monotonic() - t < 3


def test_cancel_returns_to_active(w):
    cid, h = call_of(w)
    esc(w, cid, h)
    r = w.c.post(f"/calls/{cid}/escalation/cancel", headers=h, json={})
    assert r.status_code == 200 and r.json()["mode"] == "active"
    r = w.c.post(f"/calls/{cid}/escalation/cancel", headers=h, json={})
    assert r.status_code == 409 and r.json()["error"]["code"] == "conflict"


@pytest.mark.parametrize("hdr", [{}, {"Authorization": "Bearer nope"}, {"X-Staff-Token": STAFF}])
def test_bad_worker_token_refused(w, hdr):
    cid, _ = call_of(w)
    assert esc(w, cid, hdr).status_code == 403
    assert w.c.get(f"/calls/{cid}/directives", headers=hdr).status_code == 403
    assert w.c.post(f"/calls/{cid}/escalation/cancel", headers=hdr, json={}).status_code == 403


def test_flag_off_routes_absent(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch, humans=False)
    cid, h = call_of(w, ready=False)
    assert esc(w, cid, h).status_code in (404, 405)  # the static "/" mount answers a POST with 405
    assert w.c.get(f"/calls/{cid}/directives", headers=h).status_code == 404


def test_worker_client_end_to_end(w):
    from synapse.workers.common import CallStateClient
    cid, h = call_of(w)
    tok = h["Authorization"].split()[1]

    async def go():
        c = CallStateClient(cid, tok, agent="front_door", base_url="http://127.0.0.1:8800", transport=httpx.ASGITransport(app=w.app))
        a = await c.escalate("caller_request", "asked_for_person")
        d = await c.directives(0, 1)
        return a, d
    a, d = asyncio.run(go())
    assert a["mode"] == "waiting" and d["directives"][0]["key"] == a["directives"][0]["key"]


def test_escalate_body_cap_is_16k(w):
    cid, h = call_of(w)
    big = {"trigger": "caller_request", "reason": "asked_for_person", "attachment": att(passages=[PASSAGE] * 5)}
    assert w.c.post(f"/calls/{cid}/escalate", headers=h, json=big).status_code == 200  # was 413 at 4096
    huge = {**big, "attachment": {"summary": "x" * 17000}}
    assert w.c.post(f"/calls/{cid}/escalate", headers=h, json=huge).status_code == 413


@pytest.mark.parametrize("q", ["wait=nan", "wait=inf", "wait=-1", "wait=31", "after=-1"])
def test_directives_query_bounded(w, q):
    cid, h = call_of(w)
    assert w.c.get(f"/calls/{cid}/directives?{q}", headers=h).status_code == 422


def test_escalate_hits_rule_P40_and_audits_the_same_action(tmp_path, monkeypatch):
    from tests.test_callstate_policy import chain_rows, make_chain
    chain = make_chain(tmp_path)
    root = tmp_path / "committed"  # the committed flows, so live edits in the repo's flows/ cannot add rows
    root.mkdir()
    subprocess.run(f"git archive HEAD flows | tar -x -C {root}", shell=True, check=True, cwd=Path(__file__).parent.parent)
    monkeypatch.setenv("FLOWS_ROOT", str(root / "flows"))
    w = World(tmp_path, monkeypatch, audit_chain=chain)
    cid, h = call_of(w)
    assert esc(w, cid, h).status_code == 200
    decision = chain_rows(chain, action="escalation.raise", call_id=cid, kind="attempt")
    assert [(r["decision"], r["rule_id"]) for r in decision] == [("allow", "P40")]
    assert {r["action"] for r in chain_rows(chain, call_id=cid) if r["action"].startswith("escalation.")} == {"escalation.raise"}
    assert {r["action"] for r in w.rows() if r["call_id"] == cid} == {"escalation.raise", "flow"}  # the route's row, and the flow's move to its escalate step


def test_a_refused_escalate_closes_its_attempt_as_a_refusal_in_both_logs(tmp_path, monkeypatch):
    from tests.test_callstate_policy import chain_rows, make_chain
    chain = make_chain(tmp_path)
    w = World(tmp_path, monkeypatch, audit_chain=chain)
    cid, h = call_of(w)
    eng = w.app.state.escalation  # the model caps the attachment (a 422); the engine's own cap is the second line
    for a in ({"x": "x" * 13000}, {"x": "1234 a " * 1700}):  # the second is under the cap raw, over it once the digits are masked
        with pytest.raises(Exception, match="attachment_too_large"):
            eng.trigger(cid, "front_door", "caller_request", "asked_for_person", attachment=a)
    assert eng.store.open_escalation_of(cid) is None
    assert esc(w, cid, h, attachment=att(passages=[PASSAGE] * 7)).status_code == 422


@pytest.mark.parametrize("field,value", [("trigger", "bogus"), ("reason", "pin 1234 card 4111111111111111"), ("reason", "bogus")])
def test_trigger_and_reason_outside_the_closed_lists_are_422_and_close_the_attempt(tmp_path, monkeypatch, field, value):
    from tests.test_callstate_policy import chain_rows, make_chain
    chain = make_chain(tmp_path)
    w = World(tmp_path, monkeypatch, audit_chain=chain)
    cid, h = call_of(w)
    assert esc(w, cid, h, **{field: value}).status_code == 422
    rows = chain_rows(chain, action="escalation.raise", call_id=cid)
    assert [(r["kind"], r["decision"]) for r in rows] == [("attempt", "allow"), ("outcome", "error")]
    assert w.app.state.escalation.store.open_escalation_of(cid) is None and not chain.degraded


@pytest.mark.parametrize("trigger,reason", [("regulated_topic", t) for t in
                                            ("complaint", "bereavement", "fraud", "financial_difficulty", "vulnerability", "legal", "investment")]
                         + [(t, t) for t in ("knowledge_refused", "regulated_topic", "low_confidence")])
def test_the_knowledge_workers_triggers_and_reasons_are_accepted(w, trigger, reason):
    cid, h = call_of(w)
    assert esc(w, cid, h, trigger=trigger, reason=reason).status_code == 200


def test_a_flow_route_to_an_escalate_step_queues_the_caller(w):
    """The worker's realiser sends flow_step/flow when a flow route (not handoff_human) reaches an escalate step."""
    cid, h = call_of(w)
    r = esc(w, cid, h, trigger="flow_step", reason="flow")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["eid"] and body["mode"] == "waiting" and [d["key"] for d in body["directives"]][:1] == ["queued"]
    w.app.state.escalation.tick()
    assert w.c.get("/staff/escalations/offers", headers=w.h()).json()["offers"][0]["summary"] == "The call was passed to a person."


def test_every_string_in_the_attachment_is_masked_before_it_is_stored(w):
    cid, _ = call_of(w)
    a = {"question": "my pin is 4321", "summary": "card 4111 1111 1111 1111", "passages": [{"text": "pin four three two one"}],
         "nested": {"deep": ["1234"]}}
    w.app.state.escalation.trigger(cid, "front_door", "caller_request", "asked_for_person", attachment=a)  # the engine takes any dict
    stored = json.dumps(w.app.state.escalation.store.open_escalation_of(cid).attachment)
    for secret in ("4321", "4111", "four three two one", "1234"):
        assert secret not in stored, secret


def _closed_422(w, chain, cid, h, **kw):
    from tests.test_callstate_policy import chain_rows
    assert esc(w, cid, h, **kw).status_code == 422
    assert w.app.state.escalation.store.open_escalation_of(cid) is None and not chain.degraded
    assert chain_rows(chain, action="escalation.raise", call_id=cid, kind="outcome")[0]["reason"] == "invalid request"
    assert [(r["outcome"], r["reason"]) for r in w.rows() if r["call_id"] == cid] == [("refused", "invalid request")]


@pytest.mark.parametrize("bad", [{"num_card": 4111111111111111, "num_pin": 1357}, {"card 4111111111111111": "x"}, {"answer_id": AID},
                                 {"answer_id": "41111111111111111357135713571357"}, {"gate_score": "x"}, {"gate_score": 4111111111111111},
                                 {"gate_score": "4111111111111111"}, {"gate_score": 1357}, {"gate_score": -1357},
                                 {"passages": [{**PASSAGE, "effective_date": "1357-98-76"}]},
                                 {"passages": [{**PASSAGE, "effective_date": "٢٠٢٥-٠١-٣١"}]}, {"passages": [{**PASSAGE, "extra": "x"}]}])
def test_numeric_leaves_arbitrary_keys_and_bad_ids_in_the_attachment_are_422_and_nothing_is_stored(tmp_path, monkeypatch, bad):
    from tests.test_callstate_policy import make_chain
    chain = make_chain(tmp_path)
    w = World(tmp_path, monkeypatch, audit_chain=chain)
    cid, h = call_of(w)
    _closed_422(w, chain, cid, h, attachment={**att(), **bad})
    assert "4111111111111111" not in json.dumps(w.rows()) and "1357" not in json.dumps(w.rows())


def test_a_valid_knowledge_attachment_keeps_its_id_and_date_and_masks_its_text(w):
    cid, h = call_of(w)
    p = {**PASSAGE, "text": "card 4111 1111 1111 1111"}
    assert esc(w, cid, h, attachment=att(question="my pin is 4321", passages=[p])).status_code == 200
    a = w.app.state.escalation.store.open_escalation_of(cid).attachment
    assert "answer_id" not in a and a["passages"][0]["effective_date"] == DAY
    assert "4321" not in a["question"] and "4111" not in a["passages"][0]["text"]


def test_an_unexpected_error_in_escalate_is_a_registered_reason_and_one_legacy_row(tmp_path, monkeypatch):
    from tests.test_callstate_policy import chain_rows, make_chain
    chain = make_chain(tmp_path)
    w = World(tmp_path, monkeypatch, audit_chain=chain)
    cid, h = call_of(w)
    def boom(*a, **k):
        raise RuntimeError("secret 4111111111111111")
    monkeypatch.setattr(w.app.state.escalation, "trigger", boom)
    with pytest.raises(RuntimeError):
        esc(w, cid, h)
    assert chain_rows(chain, action="escalation.raise", call_id=cid, kind="outcome")[0]["reason"] == "state unavailable"
    assert [(r["outcome"], r["reason"]) for r in w.rows() if r["call_id"] == cid] == [("error", "state unavailable")]


def test_key_masking_in_the_engine_is_defence_in_depth(w):
    cid, _ = call_of(w)
    w.app.state.escalation.trigger(cid, "front_door", "caller_request", "asked_for_person",
                                   attachment={"4111 1111 1111 1111": "a", "five five five five": "b"})
    stored = json.dumps(w.app.state.escalation.store.open_escalation_of(cid).attachment)
    assert "4111" not in stored and "five five" not in stored


@pytest.mark.parametrize("raw", ["NaN", "Infinity", "-Infinity", "1e400", "-1e400"])
def test_non_finite_gate_scores_on_the_wire_are_422_and_nothing_is_stored(tmp_path, monkeypatch, raw):
    import json as j
    from tests.test_callstate_policy import chain_rows, make_chain
    chain = make_chain(tmp_path)
    w = World(tmp_path, monkeypatch, audit_chain=chain)
    cid, h = call_of(w)
    body = j.dumps({"trigger": "caller_request", "reason": "asked_for_person", "attachment": {**att(), "gate_score": 0}}).replace('"gate_score": 0', f'"gate_score": {raw}')
    r = w.c.post(f"/calls/{cid}/escalate", headers={**h, "Content-Type": "application/json"}, content=body)
    assert r.status_code == 422
    assert w.app.state.escalation.store.open_escalation_of(cid) is None and not chain.degraded
    assert [(x["outcome"], x["reason"]) for x in w.rows() if x["call_id"] == cid] == [("refused", "invalid request")]
    assert chain_rows(chain, action="escalation.raise", call_id=cid, kind="outcome")[0]["reason"] == "invalid request"


def test_guard_flag_injection_with_nobody_staffed_holds_the_caller_then_hands_back_unstaffed(w):
    cid, h = call_of(w, ready=False)  # nobody signed in: the engine holds the caller for the window (R22), mode waiting
    assert w.c.post(f"/calls/{cid}/guard_flag", headers=h, json={"kind": "injection"}).status_code == 204
    reasons = {x["reason"] for x in w.rows() if x.get("call_id") == cid}
    eng = w.app.state.escalation
    assert "guard escalation requested" in reasons and "guard escalation not queued" not in reasons and eng.mode(cid) == "waiting"
    w.t += eng.hold_s
    eng.tick()
    e = eng.store.conn.execute("SELECT state FROM escalations WHERE call_id=?", (cid,)).fetchall()
    assert [r[0] for r in e] == ["unstaffed"] and eng.mode(cid) == "active"  # R23: told "nobody", back with the agent


def test_guard_flag_injection_with_nobody_staffed_leaves_a_not_queued_row_and_a_log_line(w, caplog):
    w.app.state.escalation.hold_s = 0  # no hold window: the engine answers unstaffed (R1), mode active
    cid, h = call_of(w, ready=False)
    with caplog.at_level("INFO", logger="synapse.callstate"):
        assert w.c.post(f"/calls/{cid}/guard_flag", headers=h, json={"kind": "injection"}).status_code == 204
    assert "guard escalation not queued" in {x["reason"] for x in w.rows() if x.get("call_id") == cid}
    assert any("guard flag kind=injection" in r.getMessage() and "mode=active" in r.getMessage() for r in caplog.records)


@pytest.mark.parametrize("bad", ["bogus", "", "ACTIVE", "active "])
def test_directives_mode_must_be_a_known_mode(w, bad):
    cid, h = call_of(w)
    assert w.c.get(f"/calls/{cid}/directives", params={"mode": bad}, headers=h).status_code == 422


@pytest.mark.parametrize("reason", ["context_limit", "context_overflow"])
def test_the_long_call_hand_over_is_accepted(w, reason):
    """compaction.py: code hands a long call to a person with its own trigger and reason, never a model's words."""
    cid, h = call_of(w)
    assert esc(w, cid, h, trigger="context_limit", reason=reason).status_code == 200


def test_the_spend_cap_hand_over_is_accepted_and_the_desk_says_why(w):
    """compaction.py: a call past its spend budget goes to a person with reason cost_limit, not cannot_help."""
    cid, h = call_of(w)
    r = esc(w, cid, h, trigger="ai_flag", reason="cost_limit")
    assert r.status_code == 200
    from synapse.callstate.staff_escalation import person_note
    assert "spend cap" in person_note({"record": w.app.state.calls[cid]["record"], "id": cid}, "cost_limit")["summary"]
