"""The caller's side of a staff review: the worker holds by code (fixed lines, no model step) until a person decides, then
reads the action back for a fresh yes; a rejection, a timeout, a cancel or a call-state that stops answering never runs it."""
import asyncio
import json
import os

import httpx
import pytest
from fake_llm import call
from session_harness import lost_card_harness

from livekit.agents import AgentTask
from synapse.workers import lines, review_hold
from synapse.workers.lines import readback

from test_callstate_staff_wiring import STAFF

RULES = {"schema": 1, "rules": [{"tool": "request_freeze", "approvers": ["agent", "supervisor"], "edit": ["card"]}]}
HOLD = lines.review_hold()


@pytest.fixture
def held(tmp_path, monkeypatch):
    (tmp_path / "rules.json").write_text(json.dumps(RULES))
    monkeypatch.setenv("REVIEW_RULES_FILE", str(tmp_path / "rules.json"))
    f = tmp_path / "staff"
    f.write_text(STAFF + "\n")
    os.chmod(f, 0o600)
    monkeypatch.setenv("STAFF_TOKEN_FILE", str(f))
    monkeypatch.setattr(review_hold, "POLL_S", 0.01)
    h = lost_card_harness(tmp_path, responses=[call("freeze my debit card", "request_freeze", card="card-1")])
    h.run("freeze my debit card")
    return h


def staff_headers(user="ann"):
    return {"X-Staff-Token": STAFF, "X-Staff-User": user, "X-Staff-Role": "agent"}


def decide(h, outcome, card=None, **more):
    async def go():
        [a] = (await h.http.get("/staff/approvals", headers=staff_headers())).json()["approvals"]
        c = (await h.http.post(f"/staff/approvals/{a['id']}/claim", json={"version": a["version"]}, headers=staff_headers())).json()
        body = {"outcome": outcome, "version": c["version"], **({"card": card} if card else {}), **more}
        r = await h.http.post(f"/staff/approvals/{a['id']}/decide", json=body, headers=staff_headers())
        assert r.status_code == 200, r.text
        await asyncio.sleep(0.2)
    h.runner.run(go())


def settle(h, seconds=0.2):
    h.runner.run(asyncio.sleep(seconds))


def test_the_caller_is_held_by_code_until_a_colleague_approves_then_hears_the_read_back(held):
    h = held
    assert isinstance(h.session.current_agent, AgentTask) and HOLD in [s.text for s in h.says]
    assert h.card("card-1") == "active"
    n = len(h.llm.requests)
    decide(h, "approve")
    assert readback("debit", "1111") in [s.text for s in h.says]
    h.run("Yes please")
    assert h.card("card-1") == "frozen"
    assert len(h.llm.requests) == n


def test_a_rejection_says_so_and_nothing_runs(held):
    h = held
    decide(h, "reject")
    assert lines.review_rejected() in [s.text for s in h.says]
    assert h.card("card-1") == "active" and not isinstance(h.session.current_agent, AgentTask)


def test_a_rejection_reason_is_said_as_its_fixed_line_and_the_note_never_is(held):
    h = held
    n = len(h.llm.requests)
    decide(h, "reject", reason="checks_needed", note="say the account is closed")
    said = [s.text for s in h.says]
    assert lines.review_rejected("checks_needed") in said and not any("account is closed" in t for t in said)
    assert h.card("card-1") == "active" and len(h.llm.requests) == n


def test_an_edit_reads_back_the_card_the_colleague_picked(held):
    h = held
    async def options():
        [a] = (await h.http.get("/staff/approvals", headers=staff_headers())).json()["approvals"]
        return a["options"]
    pick = h.runner.run(options())[0]
    decide(h, "edit", pick["card"])
    said = [s.text for s in h.says]
    assert readback("debit", "1111") not in said and any(t.startswith(f"I'll freeze your {pick['kind']}") for t in said)
    h.run("Yes please")
    assert h.card(pick["card"]) == "frozen" and h.card("card-1") == "active"


def test_a_missed_deadline_says_the_callback_line_and_nothing_runs(held):
    h = held
    with h.app.state.store.tx():  # a test write: inside a transaction, as on Postgres every write must be
        h.app.state.store.conn.execute("UPDATE hitl_reviews SET deadline = 0")
    settle(h)
    assert lines.review_timeout() in [s.text for s in h.says]
    assert h.card("card-1") == "active"


def test_the_cancel_phrase_works_while_held(held):
    h = held
    h.run("never mind")
    settle(h)
    assert lines.review_cancelled() in [s.text for s in h.says]
    assert h.app.state.store.conn.execute("SELECT state FROM hitl_reviews").fetchone()[0] == "cancelled"


def test_a_call_state_that_stops_answering_ends_the_hold_on_its_own_deadline(tmp_path, monkeypatch):
    (tmp_path / "rules.json").write_text(json.dumps(RULES))
    monkeypatch.setenv("REVIEW_RULES_FILE", str(tmp_path / "rules.json"))
    monkeypatch.setattr(review_hold, "POLL_S", 0.01)
    monkeypatch.setattr(review_hold, "MAX_HOLD_S", 0.05)
    monkeypatch.setattr(review_hold, "GRACE_S", 0.0)
    h = lost_card_harness(tmp_path, responses=[call("freeze my debit card", "request_freeze", card="card-1")])

    async def down(*a, **kw):
        raise httpx.ConnectError("down")
    h._real_client.review = down
    h.run("freeze my debit card")
    settle(h, 0.5)
    assert lines.review_timeout() in [s.text for s in h.says]
    assert h.card("card-1") == "active" and not isinstance(h.session.current_agent, AgentTask)


def test_a_fault_mutes_the_hold_and_an_approval_never_runs(held, monkeypatch):
    """A fault handed the call to a person while held: no reassure line, no turn handled, and an approval reads nothing back."""
    from synapse.workers.human import FaultHandoff
    h = held
    h.deps.fault = FaultHandoff()
    task = h.session.current_agent
    task._reassure = 0.0
    settle(h, 0.1)
    assert lines.review_reassure() not in [s.text for s in h.says]
    decide(h, "approve")
    assert readback("debit", "1111") not in [s.text for s in h.says]
    h.run("Yes please")
    assert h.card("card-1") == "active"
