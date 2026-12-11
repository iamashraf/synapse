"""callstate/explain.py: one call's decisions from the audit file (closed fields only) and the grounding its agent lines kept."""
import json

from synapse.callstate.explain import EXPLAIN_ACTIONS, read_call_explain
from synapse.callstate.transcript import groundings
from synapse.console.explain_api import EXPLAIN_ACTIONS as CONSOLE_EXPLAIN_ACTIONS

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
         "prompt_version": "v007", "prompt_sha256": "a" * 64, "flow_version": "lost_card_line@3"},
        {"at": "2026-12-01T10:00:05Z", "action": "guard_flag", "outcome": "allowed", "reason": "guard lock engaged",
         "rules": ["prompt_injection"], "policy_sha256": "c" * 64}]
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


def test_console_and_callstate_name_the_same_decisions():
    assert CONSOLE_EXPLAIN_ACTIONS == EXPLAIN_ACTIONS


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
