"""callstate/explain.py: one call's decisions from the audit file (closed fields only) and the grounding its agent lines kept."""
import json

from synapse.callstate.explain import read_call_explain
from synapse.callstate.transcript import groundings

PIN = {"acting_agent": "lost_card", "prompt_id": "lost_card", "prompt_version": "v007", "prompt": "lost_card/v007",
       "prompt_sha256": "a" * 64, "system_sha256": "b" * 64, "flow_version": "lost_card_line@3"}


def rows(tmp_path, *rs, tail=""):
    p = tmp_path / "audit.jsonl"
    p.write_text("".join(json.dumps(r) + "\n" for r in rs) + tail)
    return p


def row(action="otp_verify", outcome="refused", reason="code wrong", call_id="c1", ts="2026-12-01T10:00:05+00:00", **kw):
    return {"ts": ts, "call_id": call_id, "customer_id": "C0001", "action": action, "outcome": outcome, "reason": reason,
            "trace_id": "t" * 32, "agent": "voice-worker", **kw}


def test_closed_fields_only(tmp_path):
    p = rows(tmp_path, row(card_id="CARD-1", staff_id="s1", staff_name="ann", size=12, **PIN),
             row("guard_flag", "allowed", "guard lock engaged", rules=["prompt_injection"], policy_sha256="c" * 64))
    items = read_call_explain(p, "c1")["items"]
    assert items == [
        {"at": "2026-12-01T10:00:05Z", "action": "otp_verify", "outcome": "refused", "reason": "code wrong", "acting_agent": "lost_card",
         "prompt_version": "v007", "prompt_sha256": "a" * 64, "flow_version": "lost_card_line@3",
         "by": "identity_check", "by_kind": "code"},
        {"at": "2026-12-01T10:00:05Z", "action": "guard_flag", "outcome": "allowed", "reason": "guard lock engaged",
         "rules": ["prompt_injection"], "policy_sha256": "c" * 64, "by": "message_guard", "by_kind": "rule"}]
    assert "C0001" not in json.dumps(items) and "CARD-1" not in json.dumps(items) and "ann" not in json.dumps(items)


def test_only_this_call_and_only_decisions(tmp_path):
    p = rows(tmp_path, row(call_id="c2"), row(call_id=None), row("joined", "allowed", "knowledge"), row("transcript_export", "allowed"),
             row("handoff", "allowed", "", step="billing"), tail='{"ts": "2026')
    assert [(i["action"], i.get("step")) for i in read_call_explain(p, "c1")["items"]] == [("joined", None), ("handoff", "billing")]


def test_flow_rows_only_for_holds_and_away_and_never_against_the_cap(tmp_path):
    moves = [row("flow", "enter", "verify") for _ in range(5)] + [row("flow", "refused", "stale position"), row("flow", "refused", "not_due")]
    p = rows(tmp_path, *moves, row("flow", "hold", "hold_limit"), row("flow", "away", "caller away"))
    out = read_call_explain(p, "c1", limit=2)
    assert [(i["action"], i["outcome"]) for i in out["items"]] == [("flow", "hold"), ("flow", "away")] and out["truncated"] is False


def test_limit_marks_truncated_and_a_missing_file_is_empty(tmp_path):
    p = rows(tmp_path, *[row() for _ in range(3)])
    out = read_call_explain(p, "c1", limit=2)
    assert len(out["items"]) == 2 and out["truncated"] is True
    assert read_call_explain(tmp_path / "none.jsonl", "c1") == {"items": [], "truncated": False}


def test_groundings_by_seq_masked_again():
    lines = [{"seq": 1, "at": "x", "who": "caller", "text": "hi"},
             {"seq": 2, "at": "x", "who": "agent", "text": "a", "grounding": {
                 "status": "answered", "gate_score": 0.82,
                 "sources": [{"passage_id": "p1", "document": "Fees 4821", "heading_path": "Cards > Lost", "effective_date": "2026-01-01"}]}},
             {"seq": 3, "at": "x", "who": "agent", "text": "b"}]
    out = groundings(lines)
    assert [g["seq"] for g in out] == [2] and out[0]["gate_score"] == 0.82 and out[0]["status"] == "answered"
    src = out[0]["sources"][0]
    assert "4821" not in src["document"] and src["effective_date"] == "2026-01-01" and src["heading_path"] == "Cards > Lost"


def test_tool_calls_gates_and_human_decisions_show(tmp_path):
    shown = [("get_balance", "allowed"), ("list_transactions", "refused"), ("list_cards", "allowed"), ("open_dispute", "allowed"),
             ("tool.connector_call", "allowed"), ("tool.connector_call", "refused"), ("tool.breaker", "changed"),
             ("coach", "allowed"), ("intervention", "allowed"), ("field_fix", "allowed"), ("review", "allowed"),
             ("review_claim", "allowed"), ("review_decide", "allowed"), ("escalation.raise", "ok"), ("escalation.cancel", "ok"),
             ("staff.escalation_accept", "ok"), ("staff.escalation_decline", "ok"), ("staff.escalation_transfer", "ok"),
             ("staff.escalation_hand_back", "ok"), ("staff.escalation_end_call", "ok"), ("staff.wrapup", "ok"),
             ("voice_leg", "allowed"), ("feedback", "allowed")]
    p = rows(tmp_path, *[row(a, o, "x", rule="P7") for a, o in shown], row("staff.call_read", "ok"))
    items = read_call_explain(p, "c1")["items"]
    assert [(i["action"], i["outcome"]) for i in items] == shown
    assert all(i["rule"] == "P7" for i in items)


def test_studio_tool_rows_show_and_a_run_row_carries_how_the_run_went(tmp_path):
    p = rows(tmp_path, row("tool.check", "allowed", "dr_one_hours", rule="P8M"),
             row("tool.event", "allowed", "dr_one_hours", rule="P8ME", tool_version="v001", tool_outcome="failed", latency_ms=62),
             row("tool.write", "refused", "not in step", rule="P8W"), row("tool.confirm", "allowed", "book_slot", rule="P8W"))
    items = read_call_explain(p, "c1")["items"]
    assert [(i["action"], i["outcome"], i["reason"]) for i in items] == [
        ("tool.check", "allowed", "dr_one_hours"), ("tool.event", "failed", "dr_one_hours"),
        ("tool.write", "refused", "not in step"), ("tool.confirm", "allowed", "book_slot")]
    assert all("latency_ms" not in i and "tool_version" not in i for i in items)


def test_an_unverified_callers_refused_memory_save_is_not_a_fault():
    from synapse.console.explain_api import assemble
    failed = {"at": "2026-12-01T10:00:09.000000Z", "action": "memory.save", "outcome": "error", "reason": "memory_transcript", "tool": None}
    src = {"decisions": {"items": []}, "worker": {"state": "ok", "items": [failed], "engine": None}, "cost": None}
    for tier, kept in (("unverified", 0), ("verified", 1)):
        out = assemble("a" * 32, {**src, "call": {"state": "ended", "tier": tier}})
        assert sum(len(t["worker"]) for t in out["turns"]) == kept, tier


def test_an_escalation_raise_row_names_its_queue(tmp_path):
    p = rows(tmp_path, row("escalation.raise", "ok", "escalation queued", queue="general", resource="esc:abc"))
    assert read_call_explain(p, "c1")["items"][0]["queue"] == "general"


def test_a_staff_row_names_the_person_by_sign_in_name_only(tmp_path):
    staff = dict(staff_id="stf-0001", staff_user="demo-agent-1", staff_role="agent", staff_email="d@x.test")
    p = rows(tmp_path, *[row(a, "ok", "x", **staff) for a in ("staff.escalation_accept", "staff.escalation_decline", "staff.escalation_hand_back",
                                                              "staff.escalation_end_call")],
             row("escalation.raise", "ok", "escalation queued", **staff), row("otp_verify", "ok", **staff))
    items = read_call_explain(p, "c1")["items"]
    assert [(i.get("by"), i.get("by_kind")) for i in items] == [("demo-agent-1", "person")] * 4 + [(None, None), ("identity_check", "code")]  # a raise names no agent here
    out = json.dumps(items)
    assert "stf-0001" not in out and "d@x.test" not in out


ACTORS = [  # (row, expected by, expected by_kind): every actor kind, derived from the row alone
    (row("take_over", "allowed", "x", staff_user="sam"), "sam", "person"),
    (row("review_decide", "allowed", "x", actor="sam"), "sam", "person"),
    (row("staff.call_end", "ok", "staff ended call", staff_user="sue"), "sue", "person"),  # a supervisor ended a stuck call
    (row("field_fix", "allowed", "x", staff_user="sam", actor="staff:stf-1"), "sam", "person"),
    (row("freeze_card", "allowed", "x", **PIN), "lost_card", "agent"),
    (row("tool.event", "allowed", "t", tool_outcome="ok", **PIN), "lost_card", "agent"),
    (row("coach", "allowed", "x", actor="observer"), "observer", "agent"),
    (row("reply_guard", "refused", "topic_blocked"), "topic_blocked", "rule"),
    (row("guard_flag", "allowed", "guard lock engaged", rules=["r1"]), "message_guard", "rule"),
    (row("freeze_card", "refused", "x", rule="P8", **PIN), "P8", "rule"),
    (row("tool_refused", "refused", "call locked"), "call_lock", "code"),
    (row("tool_refused", "refused", "input over its limit"), "input_limit", "rule"),
    (row("otp_verify", "refused"), "identity_check", "code"),
    (row("tool.event", "allowed", "t", tool_outcome="over_limit"), "result_limit", "code"),
    (row("flow", "hold", "waiting"), "flow_engine", "code"),
    (row("confirm_freeze", "allowed", "x"), "caller", "caller"),
    (row("feedback", "allowed", ""), "caller", "caller"),
]


def test_every_decision_names_its_actor_server_side_and_leaks_no_id(tmp_path):
    p = rows(tmp_path, *[r for r, _, _ in ACTORS])
    got = [(i.get("by"), i.get("by_kind")) for i in read_call_explain(p, "c1")["items"]]
    assert got == [(b, k) for _, b, k in ACTORS]
    assert "stf-1" not in json.dumps(read_call_explain(p, "c1"))


def test_an_agent_act_with_no_acting_agent_stays_unnamed(tmp_path):
    p = rows(tmp_path, row("get_balance", "allowed", "x"))
    assert "by" not in read_call_explain(p, "c1")["items"][0]


def test_every_explain_action_and_worker_row_names_an_actor():
    from synapse.callstate.explain import EXPLAIN_ACTIONS, actor_of
    from synapse.console.explain_api import WORKER_ACTIONS, worker_actor
    base = {"call_id": "c1", "outcome": "allowed", "reason": "x"}
    # what the row really carries per writer: a staff row its sign-in name, an agent row its acting agent, an MCP-relayed row
    # (tool.check, tool.write, tool.event) its deciding rule and a worker's escalation raise its trigger
    extra = {"tool.event": {"reason": "crm_lookup", "rule": "P8ME"}, "tool.check": {"rule": "P8M"}, "tool.write": {"rule": "P8M"},
             "escalation.raise": {"reason": "escalation queued", "trigger": "hop_limit"}, "reply_guard": {"reason": "pii_leak"},
             "tool_refused": {"reason": "call locked"}, "coach": {"actor": "coach_1"}, "intervention": {"actor": "obs_1"}}
    for a in EXPLAIN_ACTIONS:
        row = {**base, "action": a, "staff_user": "ann", "acting_agent": "lost_card", **extra.get(a, {})}
        assert actor_of(row) is not None, a
        if a in ("tool.event", "tool.check", "tool.write", "escalation.raise"):  # no acting agent: the MCP relay and the route write none
            assert actor_of({**row, "acting_agent": None}) is not None, a
    assert actor_of({**base, "action": "tool.event", "reason": "crm_lookup"}) == ("crm_lookup", "code")
    assert actor_of({**base, "action": "tool.check", "rule": "P8M"}) == ("P8M", "rule")
    assert actor_of({**base, "action": "escalation.raise", "trigger": "caller_request"}) == ("caller", "caller")
    assert actor_of({**base, "action": "escalation.raise", "trigger": "ai_flag", "acting_agent": "billing"}) == ("billing", "agent")
    assert actor_of({**base, "action": "escalation.raise", "reason": "escalation limit"}) == ("escalation_limit", "code")
    for a in WORKER_ACTIONS:
        for res in ("agent:billing", "tool:crm_lookup", "tool:*", None):
            if a == "memory.save" or res:
                assert worker_actor(a, res).get("by_kind"), (a, res)
    assert worker_actor("turn.model", None) == {}  # a worker row under no agent or tool holds nothing to name
