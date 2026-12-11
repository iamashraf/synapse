"""One call's decisions from call-state's own audit file, for the console's Explain drawer: what the agent did or was
refused, the reason call-state wrote, the guard rules that fired and the prompt and flow pin it acted on.

A whitelist of closed fields: no customer, card, staff or trace ids, no sizes and no caller text. The console masks the
reason again."""
import json
from pathlib import Path

from synapse.callstate.actions import _utc_z

# the verification checks, hand-offs, guard and worker refusals, card acts, bank reads, connector gates, studio tool calls and people's decisions; the console's copy is pinned equal by a test
EXPLAIN_ACTIONS = ("chat_verify_start", "otp_issued", "otp_verify", "dob_verify", "verify", "voice_verify", "handoff", "joined", "guard_flag",
                   "tool_refused", "request_freeze", "confirm_freeze", "freeze_card", "request_order_card", "confirm_order_card",
                   "order_card", "take_over", "flow",
                   "request_dispute", "confirm_dispute", "get_balance", "list_transactions", "list_cards", "open_dispute", "tool.connector_call", "tool.breaker",
                   "tool.check", "tool.write", "tool.confirm", "tool.event",
                   "coach", "intervention", "field_fix", "review", "review_claim", "review_decide", "escalation.raise",
                   "escalation.cancel", "staff.escalation_accept", "staff.escalation_decline", "staff.escalation_transfer",
                   "staff.escalation_hand_back", "staff.escalation_end_call", "staff.wrapup", "voice_leg", "chat_leg", "feedback")
# of the flow rows only holds and the caller-away end: every move writes an `enter` row (the steps section shows moves), and
# normal races (stale position, not_due) are not refusals the drawer should count
FLOW_SHOWN = ("hold", "away")
FIELDS = ("action", "outcome", "reason", "rule", "rules", "policy_sha256", "step", "acting_agent", "prompt_version", "prompt_sha256", "flow_version", "route_reason", "admitted_by", "turn", "queue")


def read_call_explain(path: Path, call_id: str, limit: int = 200) -> dict:
    items, truncated = [], False
    try:
        # shortcut: scans the whole AUDIT_LOG per read, as read_actions does; upgrade to a per-call index past a few MB
        with Path(path).open() as f:
            for line in f:
                try:
                    row = json.loads(line)
                except ValueError:
                    continue  # a write in flight
                if not isinstance(row, dict) or row.get("call_id") != call_id or row.get("action") not in EXPLAIN_ACTIONS \
                        or (row["action"] == "flow" and row.get("outcome") not in FLOW_SHOWN):
                    continue
                if len(items) == limit:
                    truncated = True
                    break
                if row["action"] == "tool.event" and row.get("outcome") == "allowed":  # allowed is only the report: show how the run went
                    row["outcome"] = row.get("tool_outcome")
                items.append({"at": _utc_z(row.get("ts")), **{k: row[k] for k in FIELDS if row.get(k) not in (None, "", [])}})
    except FileNotFoundError:
        pass
    return {"items": items, "truncated": truncated}
