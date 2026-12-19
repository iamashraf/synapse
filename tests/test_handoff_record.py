"""A handoff runs only on a whole call record: the goal (intent), the verified facts and tier, the decisions (done) and
the open questions (pending) must be present with their types. Empty is fine; missing is not. A record that fails is
never filled with defaults: the new agent is not started and the caller goes to a person. Scripted model, no Claude."""
import json

from fake_llm import call
from session_harness import harness

from synapse.workers import base, lines
from synapse.workers.handoff import handoff_gaps

WHOLE = {"intent": "", "facts": {}, "done": [], "pending": [], "tier": "voice_verified"}


def test_only_a_missing_or_mistyped_field_is_a_gap():
    assert handoff_gaps(WHOLE) == [] and handoff_gaps({**WHOLE, "summary": "x", "hops": 2}) == []
    assert handoff_gaps({"tier": "unverified"}) == ["intent", "facts", "done", "pending"]
    assert handoff_gaps({**WHOLE, "pending": "card"}) == ["pending"]


def thin_record(tmp_path, monkeypatch, escalate):
    h = harness(tmp_path, responses=[call("I lost my card", "transfer", target="lost_card", reason="caller_need")], verified=True)
    h.rows = []
    monkeypatch.setattr(base, "audit_rows", lambda call_id, agent, rows: h.rows.extend(rows))
    client = h.deps.client
    real = client.get_record

    async def thin():
        return {"tier": (await real())["tier"]}  # facts, done, pending and intent are missing
    client.get_record = thin
    client.escalate = escalate
    h.run("I lost my card")
    return h


def test_a_record_with_missing_fields_goes_to_a_person_and_no_agent_starts(tmp_path, monkeypatch):
    asked = []

    async def escalate(trigger, reason, attachment):
        asked.append((trigger, reason))
        return {"mode": "waiting", "directives": [{"seq": 1, "key": "queued"}]}
    h = thin_record(tmp_path, monkeypatch, escalate)
    assert h.session.current_agent.label == "front_door"
    assert asked == [("ai_flag", "cannot_help")]
    assert h.rows == [("route.caller_need", "error", "route_record_invalid")]
    assert h.deps.mode == "waiting" and not h.deps.end_reason


def test_with_nobody_to_take_it_the_caller_hears_the_transfer_did_not_happen(tmp_path, monkeypatch):
    async def nobody(trigger, reason, attachment):
        raise RuntimeError("no route")
    h = thin_record(tmp_path, monkeypatch, nobody)
    assert h.session.current_agent.label == "front_door"
    assert lines.TRANSFER_DID_NOT_HAPPEN in h.assistant_texts() and not h.deps.end_reason


import pytest  # noqa: E402


@pytest.mark.parametrize("engine", ["direct", "langgraph"])
def test_a_handoff_the_record_check_refuses_never_moves_call_state(tmp_path, monkeypatch, engine):
    """The record is checked before call-state is asked: a refused handoff leaves no pending handoff, no hop and no move in
    call-state, on both worker flow engines."""
    monkeypatch.setenv("FLOW_ENGINE", engine)
    h = harness(tmp_path, responses=[call("I lost my card", "transfer", target="lost_card", reason="caller_need")], verified=True,
                engine=True)
    h.rows = []
    monkeypatch.setattr(base, "audit_rows", lambda call_id, agent, rows: h.rows.extend(rows))
    client = h.deps.client
    real, asked = client.get_record, []

    async def thin():
        return {"tier": (await real())["tier"]}
    client.get_record = thin
    real_handoff = client.request_handoff

    async def handoff(*a, **k):
        asked.append(a)
        return await real_handoff(*a, **k)
    client.request_handoff = handoff

    async def escalate(trigger, reason, attachment):
        return {"mode": "waiting", "directives": [{"seq": 1, "key": "queued"}]}
    client.escalate = escalate
    before = h.app.state.calls[h.call_id]
    hops, step = before["record"].hops, ((before.get("flow") or {}).get("pos") or {}).get("step")
    h.run("I lost my card")
    after = h.app.state.calls[h.call_id]
    assert asked == [] and h.rows == [("route.caller_need", "error", "route_record_invalid")]
    assert after["pending_handoff"] is None and after["record"].hops == hops and after["record"].active == "front_door"
    assert ((after.get("flow") or {}).get("pos") or {}).get("step") == step  # the caller's turn itself counts in the position
    assert "handoff" not in [r["action"] for r in (h.audit() if h.audit_path.exists() else [])]  # call-state never saw it


def handed_off(tmp_path, old_callstate=False):
    """A verified caller handed from the front door to lost_card: the call-state requests in order, from the transfer
    tool's first read to the join. `old_callstate`: the allow carries no record, as before it did."""
    h = harness(tmp_path, responses=[call("I lost my card", "transfer", target="lost_card", reason="caller_need")], verified=True)
    client, log = h.deps.client, []
    real_read, real_ask, real_join = client.get_record, client.request_handoff, client.mark_joined

    async def get_record():
        log.append("read")
        return await real_read()

    async def request_handoff(*a, **k):
        r = await real_ask(*a, **k)
        log.append(("allow", r.get("record", {}).get("tier")))
        return {k: v for k, v in r.items() if k != "record"} if old_callstate else r

    async def mark_joined(*a, **k):
        log.append("joined")
        return await real_join(*a, **k)
    client.get_record, client.request_handoff, client.mark_joined = get_record, request_handoff, mark_joined
    h.run("I lost my card")
    assert h.session.current_agent.label == "lost_card"
    rows = [json.loads(x) for x in h.audit_path.read_text().splitlines()]
    assert [r["reason"] for r in rows if r["action"] == "handoff" and r["outcome"] == "allowed"] == ["lost_card"]  # as before
    return log[:log.index("joined")]


def test_the_hand_off_is_built_from_the_record_the_allow_carries(tmp_path):
    path = handed_off(tmp_path)
    allow = next(e for e in path if isinstance(e, tuple))
    assert allow[1] == "strong_verified"  # the tier as call-state holds it at the allow
    assert path[path.index(allow) + 1:] == []  # no read between the allow and the join


def test_a_call_state_whose_allow_carries_no_record_is_read_again(tmp_path):
    path = handed_off(tmp_path, old_callstate=True)
    allow = next(e for e in path if isinstance(e, tuple))
    assert path[path.index(allow) + 1:] == ["read"]
