"""HITL phases 3 and 4 through the real lost-card worker on both flow engines: a correction from the desk is read back before
the freeze runs, and a take-over refuses the assistant's action while a person holds the call; then the hand-back lets it act."""
import asyncio
import json
import os

import pytest
from fake_llm import call

from synapse.workers import lines

from test_callstate_staff_wiring import H, STAFF


@pytest.fixture
def staff_env(tmp_path, monkeypatch):
    monkeypatch.delenv("REVIEW_RULES_FILE", raising=False)
    f = tmp_path / "staff"
    f.write_text(STAFF + "\n")
    os.chmod(f, 0o600)
    monkeypatch.setenv("STAFF_TOKEN_FILE", str(f))


def desk(user="ann", role="agent"):
    return {**H, "X-Staff-User": user, "X-Staff-Role": role}


def no_holds(h):
    assert h.engine.holds == 0  # the graph and call-state agreed on every move
    assert [json.loads(l) for l in h.audit_path.read_text().splitlines() if '"flow_hold"' in l or "graph_mismatch" in l] == []


@pytest.mark.parametrize("engine", ["direct", "langgraph"])
def test_a_corrected_card_is_read_back_and_only_it_is_frozen(tmp_path, monkeypatch, staff_env, engine):
    from session_harness import lost_card_harness
    monkeypatch.setenv("FLOW_ENGINE", engine)
    h = lost_card_harness(tmp_path, engine=True, responses=[call("freeze my debit card", "request_freeze", card="card-1")])
    h.run("freeze my debit card")
    said = [s.text for s in h.says]
    assert lines.readback("debit", "1111") in said

    async def correct():
        r = await h.http.post(f"/staff/calls/{h.call_id}/correct", json={"field": "card", "value": "card-2", "current": "card-1"},
                              headers=desk())
        assert r.status_code == 200, r.text
    h.runner.run(correct())
    h.run("Yes please")  # a yes to the old read-back: refused, the corrected card is read back instead
    said = [s.text for s in h.says]
    assert lines.detail_corrected() in said and lines.readback("credit", "2222") in said
    assert (h.card("card-1"), h.card("card-2")) == ("active", "active")
    h.run("Yes")
    assert (h.card("card-1"), h.card("card-2")) == ("active", "frozen")
    no_holds(h)


@pytest.mark.parametrize("engine", ["direct", "langgraph"])
def test_a_take_over_stops_the_assistant_and_the_hand_back_lets_it_act_again(tmp_path, monkeypatch, staff_env, engine):
    from session_harness import lost_card_harness
    monkeypatch.setenv("FLOW_ENGINE", engine)
    monkeypatch.setenv("ESCALATION_HUMANS", "1")
    import session_harness
    monkeypatch.setattr(session_harness.FakeDispatcher, "remove_participant", lambda self, room, identity: None, raising=False)
    h = lost_card_harness(tmp_path, engine=True, responses=[
        call("freeze my debit card", "request_freeze", card="card-1"),
        call("freeze my debit card", "request_freeze", card="card-1")])
    h.run("freeze my debit card")
    assert lines.readback("debit", "1111") in [s.text for s in h.says]
    sup = desk("sue", "supervisor")

    async def take():
        r = await h.http.post(f"/staff/calls/{h.call_id}/take_over", json={"display_name": "Sue"}, headers=sup)
        assert r.status_code == 200, r.text
        return r.json()["eid"]
    eid = h.runner.run(take())
    h.deps.mode = "passive"  # the directive pump's move (the harness runs none)
    before = len(h.says)
    h.run("Yes")  # the yes reaches the confirmation still waiting: call-state runs nothing, and the assistant says nothing
    assert h.card("card-1") == "active" and len(h.says) == before
    assert h.app.state.calls[h.call_id]["flow"]["pos"]["step"] != "freeze_confirm"

    async def hand_back():
        h.app.state.escalation.media_ok(h.call_id)
        r = await h.http.post(f"/staff/escalations/{eid}/hand_back", headers=sup,
                              json={"disposition": "callback_needed", "done": ["card_lost"], "todo": ["card_freeze"],
                                    "mood": "calm", "identity_checked": True})
        assert r.status_code == 200, r.text
    h.runner.run(hand_back())
    h.deps.mode = "active"
    h.run("freeze my debit card")
    h.run("Yes")
    assert h.card("card-1") == "frozen"
    notes = [i for i in h.session.current_agent.chat_ctx.items if i.type == "message" and "handback" in i.extra]
    assert len(notes) == 1 and "freezing a card" in notes[0].text_content  # in the agent's context: later turns keep it
    no_holds(h)
