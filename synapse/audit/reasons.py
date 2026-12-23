"""The registry of audit reasons. A reason is a template; its only slots are an enum or a letters-and-underscore name,
so no digit, token or free text can be written."""
import logging
import os
import re

log = logging.getLogger("synapse.audit")


class AuditRefused(ValueError):
    """The event cannot be written: a field fails its type or the secret scan. Subclasses ValueError."""


SLOTS = {"state": "unverified|verified|ended", "tier": "voice_verified|strong_verified", "agent": "[a-z_]{1,40}", "identity": "[a-z][a-z0-9-]{0,39}", "error": "[A-Za-z]{1,60}"}

_TEMPLATES = [
    "", "ok", "unregistered",
    "error {error}",  # the watcher: an exception class name, never its text
    "state is {state}", "unknown target", "already active", "hop limit reached", "no handoff pending for {agent}",
    "not allowed for {agent}", "agent disabled", "tier too low", "tier too low: needs {tier}", "handoff pending", "unknown card", "already frozen", "card does not belong to caller",
    "no pending freeze for this card", "no pending order for this card", "card not eligible", "already ordered", "not available",
    "unknown transaction", "no pending dispute for this transaction", "already disputed", "reason only on reject",
    *(f"review rejected: {code}" for code in ("checks_needed", "not_eligible", "team_will_call")),  # hitl.REJECT_REASONS
    "not confirmed", "call cap reached", "unknown tool", "already verified", "not found", "too few samples", "already enrolled", "store unavailable", "bad credentials", "account locked",
    "verification failed", "dispatch failed", "call ended", "line is final", "segment is final", "no such line", "too many requests", "bad token", "call refused", "forbidden", "caller not verified", "expired", "caller not joined", "caller sid required", "reverify", "not a chat call", "too many open streams", "voice unavailable", "chat unavailable", "call not ended", "already sent",
    "graph_mismatch", "agent_mismatch", "event_refused", "transition_limit", "hold_limit",
    "unknown_step", "event_not_in_step", "not_due", "too_many_transitions",
    "engine_direct", "engine_langgraph", "graph_failed",
    "not a worker event", "stale position", "line unavailable", "stored flow failed verification", "lock busy", "reloaded", "no flow", "caller sid mismatch", "not the current step", "not in step", "not granted", "wrong version", "no pending write", "bad arguments",
    "invalid query", "staff access unavailable", "body_too_large", "caller away", "past edition could not be retrieved", "no edition in that period", "offer of a person unanswered",
    "partial: memory", "partial: voiceprint", "unlocked", "was not locked", "locked until staff unlock", "pending code read", "nothing sent", "code not sent", "forgotten",
    "forgotten: memory and voiceprint", "forgotten: memory", "forgotten: voiceprint", "forgotten: nothing held",
    "invalid request", "not configured", "outcome unknown", "call state unavailable", "search unavailable", "query too long", "state unavailable", "livekit loop stopped", "answer log unavailable", "no checkpoint",
    "call locked", "verify first", "guard lock engaged", "guard escalation requested", "guard escalation not queued",
    "escalation queued", "escalation offered", "escalation connecting", "escalation live", "escalation returned",
    "escalation unstaffed", "escalation closed", "escalation transferred", "escalation transfer refused", "escalation transfer repeat", "escalation offer accepted", "escalation offer declined",
    "escalation wrap-up saved", "escalation person turn", "no such person turn", "person turn not current", "no person has the call", "a spoken person line names its speaker", "that person never held this call", "summary off", "summary refused", "jobs unavailable", "job gone", "seq repeat", "escalation handed back", "staff ended call", "monitor started", "monitor stopped", "escalation taken over", "take-over refused", "own call unlock refused", "call not monitorable", "no human agent", "monitor limit", "escalation state restored", "routing mode changed", "routing saved",
    "coach note stored", "coach limit", "coach too soon", "review open", "waiting for a person", "observer end", "observer flag",
    "observer redirect", "observer lock", "intervention not allowed", "evidence invalid", "evidence stale", "evidence does not back it", "no person to ask", "review pending", "review opened", "review claimed", "review approved", "review edited", "review rejected",
    "review timeout", "review cancelled", "review abandoned", "review superseded", "callback needed", "review not claimable",
    "review stale", "review not open", "not an approver", "edit not allowed",
    "person on call", "take-over claimed", "handed back with summary", "take-over closed",
    "field corrected", "detail corrected", "fix not allowed", "fix stale", "fix limit", "already confirmed", "not at confirm",
    "answer log unavailable", "no escalation to cancel", "not offered to you", "move not allowed", "not your team", "not assigned",
    "body_too_large", "line unavailable", "no flow", "stored flow failed verification", "not a worker event", "transcript", "stale position", "not the current step", "already frozen", "invalid query", "staff access unavailable",
    "origin", "rate_limit", "client_cap", "peer_cap", "concurrent_cap", "escalation limit",
    "rate", "too_long", "session_cap", "pin_or_card", "not_chat", "ended", "nothing asked", "not a clip",
    "wrong audience", "identity not allowed", "wrong listener", "role not allowed", "unknown action", "policy error",
    "identity_mismatch", "identity_mismatch: expected {identity}", "identity_mismatch: expected agent {agent}",
    "audit unavailable", "new participant; verification dropped", "allowed", "denied by rule", "no policy decision", "missing credential", "chain broken", "listener mismatch",
    "route skill match", "route skill fallback", "route no skill needed", "route no agent",
    "route scored skill match", "route scored skill fallback", "route scored no skill needed",
    "route history short skill match", "route history short skill fallback", "route history short no skill needed",
    "created", "updated", "submitted", "validation failed", "gate passed", "gate failed", "red team waived", "red team waiver expired", "red team rerun queued", "red team rerun claimed", "red team rerun lease exhausted", "red team rerun failed", "red team rerun done", "approved", "rejected",
    "activated", "superseded", "rolled back", "retired", "discarded", "disabled", "kill switch on", "kill switch off", "published",
    "publish failed", "bound", "rebound", "unbound", "self approval refused", "second approver required",
    "cosign required", "stale hash", "stale revision", "step-up required", "not permitted", "promoted to test", "not in test", "not in this step",
    "not a built-in edit", "not your draft", "impact not seen", "draft has unsaved changes", "reason code not allowed", "not your session",
    "narrowed: tier too low", "narrowed: call limit", "narrowed: not permitted", "narrowed: outside hours",
    "ingested", "unsupported type", "too large", "too many pages", "encrypted", "corrupt", "archive too large", "already exists", "invalid document", "invalid name", "write failed",
    "synced", "sync_pending", "sync_failed", "read_only",   # document.sync: what the provider layer reported for one provider
    "ack_past_newest",   # the sync-log ack route's refusal of a number beyond the newest event
    "refused", "off list", "misuse",
    "tool_ok", "tool_inactive", "tool_state_unreadable", "tool_bad_params", "tool_failed", "tool_tier", "tool_cap", "tool_denied",
    "tool_config_invalid", "tool_not_in_step", "tool_no_flow",
    "tool_unavailable", "tool_breaker_open", "tool_bad_shape", "tool_gate_unavailable",
    "breaker open", "breaker opened", "breaker closed", "breaker half open",
    "output_filtered", "first_token_deadline", "model_failed", "turn_wall", "tool call limit",
    "input over its limit", "a tool result was withheld by the screen", "topic_blocked", "reply_masked", "reply_capped",
    "context_budget", "context_overflow", "context_limit", "summary_failed", "summary_withheld", "cost_limit", "repeat_limit",
    "route_unknown_target", "route_not_in_step", "route_busy", "route_finish_first", "route_provider_down", "route_no_edge", "route_verify_first", "route_refused", "route_handed", "route_interrupted", "route_failed", "route_record_invalid", "memory_transcript", "memory_summary",
    "hangup", "caller_left", "goodbye", "lapse", "turn_limit", "no_colleague", "flow_end", "agent_fault", "loop", "flow fault", "observer_end", "staff_end", "closed",
    "fact added", "fact updated", "fact deleted", "duplicate fact", "retention expired", "orphans reconciled",
    "service healthy", "held", "host swap high", "stop file", "posture mismatch", "cooldown", "hourly cap", "global cap", "not allowed", "recreated", "recovery failed", "dry run", "precheck refused", "no baseline",
    "job queued", "job claimed", "job reclaimed", "job said", "job limit", "job unavailable", "job ended", "job done", "job abandoned",
]


def _compile(template: str) -> re.Pattern[str]:
    parts = re.split(r"\{(\w+)\}", template)
    return re.compile("".join(f"(?:{SLOTS[p]})" if i % 2 else re.escape(p) for i, p in enumerate(parts)))


REASONS: dict[str, re.Pattern[str]] = {t: _compile(t) for t in _TEMPLATES}


def registered(reason: str) -> bool:
    return any(p.fullmatch(reason) for p in REASONS.values())


def check(reason: str) -> str:
    """The reason itself if registered. Otherwise raise (AUDIT_STRICT=1, the tests) or return "unregistered"."""
    if registered(reason):
        return reason
    if os.environ.get("AUDIT_STRICT") == "1":
        raise AuditRefused("unregistered audit reason")
    log.error("unregistered audit reason (length %d)", len(reason))  # the text itself may be anything: never logged
    return "unregistered"
