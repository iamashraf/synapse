"""One call's decisions from call-state's own audit file, for the console's Explain drawer: what the agent did or was
refused, the reason call-state wrote, the guard rules that fired and the prompt and flow pin it acted on.

A whitelist of closed fields: no customer, card, staff or trace ids (`by` and `by_kind` name who acted: a sign-in name, an agent id or a closed code), no sizes and no caller text. The console masks the
reason again."""
import json
from pathlib import Path

from synapse.callstate.actions import _utc_z

# the verification checks, hand-offs, guard and worker refusals, card acts, bank reads, connector gates, studio tool calls and people's decisions; the console imports this one
EXPLAIN_ACTIONS = ("chat_verify_start", "otp_issued", "otp_verify", "dob_verify", "verify", "voice_verify", "handoff", "joined", "guard_flag",
                   "tool_refused", "reply_guard", "request_freeze", "confirm_freeze", "freeze_card", "request_order_card", "confirm_order_card",
                   "order_card", "take_over", "flow",
                   "request_dispute", "confirm_dispute", "get_balance", "list_transactions", "list_cards", "open_dispute", "tool.connector_call", "tool.breaker",
                   "tool.check", "tool.write", "tool.confirm", "tool.event",
                   "coach", "intervention", "field_fix", "review", "review_claim", "review_decide", "escalation.raise",
                   "escalation.cancel", "staff.escalation_accept", "staff.escalation_decline", "staff.escalation_transfer",
                   "staff.escalation_hand_back", "staff.escalation_end_call", "staff.call_end", "staff.wrapup", "voice_leg", "chat_leg", "feedback")
# of the flow rows only holds and the caller-away end: every move writes an `enter` row (the steps section shows moves), and
# normal races (stale position, not_due) are not refusals the drawer should count
FLOW_SHOWN = ("hold", "away")
# who acted, from the row alone (never client input). person: the sign-in name the console vouched for; agent: the specialist the row
# was written under (its version is the row's `version`); rule: a policy or guard rule; code: a fixed check or limit; caller: the caller's own act
PERSON = ("take_over", "review_claim", "review_decide", "field_fix")
AGENT = ("handoff", "joined", "request_freeze", "freeze_card", "request_order_card", "order_card", "request_dispute", "open_dispute", "get_balance",
         "list_transactions", "list_cards", "tool.check", "tool.write", "tool.event", "escalation.raise")
CODE = {"chat_verify_start": "identity_check", "otp_issued": "identity_check", "otp_verify": "identity_check", "dob_verify": "identity_check",
        "verify": "identity_check", "voice_verify": "identity_check", "voice_leg": "identity_check", "tool.breaker": "connector_breaker",
        "tool.connector_call": "connector_gate", "flow": "flow_engine", "review": "approval_gate", "escalation.cancel": "escalation_queue"}
CALLER = ("confirm_freeze", "confirm_order_card", "confirm_dispute", "tool.confirm", "feedback", "chat_leg")
REFUSED_BY = {"call locked": ("call_lock", "code"), "tool_not_in_step": ("step_tools", "code"), "input over its limit": ("input_limit", "rule"),
              "a tool result was withheld by the screen": ("result_screen", "rule"), "too many requests": ("rate_limit", "code")}


def actor_of(row: dict) -> tuple[str, str] | None:
    """(who, kind) for a decision row, or None when the row holds nothing to name it by: never a guess."""
    action, name = row["action"], row.get("staff_user") or row.get("actor")
    if action.startswith("staff.") or action in PERSON:
        return (name, "person") if name else None
    if action == "reply_guard":
        return (row.get("reason"), "rule") if row.get("reason") else None
    if action == "guard_flag":
        return "message_guard", "rule"
    if action == "tool_refused" and row.get("reason") in REFUSED_BY:
        return REFUSED_BY[row["reason"]]
    if row.get("outcome") == "refused" and row.get("rule"):
        return row["rule"], "rule"
    if action == "tool.event" and row.get("outcome") == "over_limit":
        return "result_limit", "code"
    if action in ("coach", "intervention"):
        return (row["actor"], "agent") if row.get("actor") else None
    if action == "escalation.raise" and not row.get("acting_agent"):  # raised by the route: the closed trigger the worker sent names who
        t = row.get("trigger")
        return ("caller", "caller") if t == "caller_request" else (t, "code") if t else ("escalation_limit", "code") if row.get("reason") == "escalation limit" else None
    if action in AGENT:
        if row.get("acting_agent"):
            return row["acting_agent"], "agent"
        # a row the MCP server relays carries no acting agent: the tool run is the tool event's actor, the deciding rule the check's and write's
        if action == "tool.event" and row.get("reason"):
            return row["reason"], "code"
        return (row["rule"], "rule") if row.get("rule") else None
    if action in CALLER:
        return "caller", "caller"
    return (CODE[action], "code") if action in CODE else None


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
                who = actor_of(row)  # a sign-in name, an agent id or a closed code: never a staff id or an email
                items.append({"at": _utc_z(row.get("ts")), **{k: row[k] for k in FIELDS if row.get(k) not in (None, "", [])},
                              **({"by": who[0], "by_kind": who[1]} if who else {})})
    except FileNotFoundError:
        pass
    return {"items": items, "truncated": truncated}
