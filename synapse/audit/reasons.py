"""The registry of audit reasons. A reason is a template; its only slots are an enum or a letters-and-underscore name,
so no digit, token or free text can be written."""
import logging
import os
import re

log = logging.getLogger("synapse.audit")


class AuditRefused(ValueError):
    """The event cannot be written: a field fails its type or the secret scan. Subclasses ValueError so pydantic's
    own validation errors and this one are caught by one except. Re-exported by synapse.audit.row."""


SLOTS = {"state": "unverified|verified|ended", "tier": "voice_verified|strong_verified", "agent": "[a-z_]{1,40}", "identity": "[a-z][a-z0-9-]{0,39}", "error": "[A-Za-z]{1,60}"}

_TEMPLATES = [
    "", "ok", "unregistered",
    "error {error}",  # the watcher: an exception class name, never its text
    # call-state today
    "state is {state}", "unknown target", "already active", "hop limit reached", "no handoff pending for {agent}",
    "not allowed for {agent}", "agent disabled", "tier too low", "tier too low: needs {tier}", "handoff pending", "unknown card", "already frozen", "card does not belong to caller",
    "no pending freeze for this card", "no pending order for this card", "card not eligible", "already ordered", "not available",
    "not confirmed", "call cap reached", "unknown tool", "already verified", "not found", "too few samples", "already enrolled", "store unavailable", "bad credentials", "account locked",
    "verification failed", "dispatch failed", "call ended", "line is final", "segment is final", "no such line", "too many requests", "bad token", "call refused", "forbidden", "caller not verified", "expired", "caller not joined", "caller sid required", "reverify", "not a chat call", "too many open streams", "voice unavailable", "chat unavailable", "call not ended", "already sent",
    # flow routes, hold, the machine's refusals, the flow store
    "graph_mismatch", "agent_mismatch", "event_refused", "transition_limit", "hold_limit",
    "unknown_step", "event_not_in_step", "not_due", "too_many_transitions",
    # the worker's flow engine (synapse/workers/flow_*.py): which engine runs the call, a graph run that failed
    "engine_direct", "engine_langgraph", "graph_failed",
    "not a worker event", "stale position", "line unavailable", "stored flow failed verification", "lock busy", "reloaded", "no flow", "caller sid mismatch", "not the current step", "not in step",
    "invalid query", "staff access unavailable", "body_too_large", "caller away",
    # memory and knowledge details
    "partial: memory", "partial: voiceprint", "unlocked", "was not locked", "locked until staff unlock", "pending code read", "nothing sent", "code not sent", "forgotten",
    "forgotten: memory and voiceprint", "forgotten: memory", "forgotten: voiceprint", "forgotten: nothing held",
    "invalid request", "not configured", "outcome unknown", "call state unavailable", "search unavailable", "state unavailable", "answer log unavailable", "no checkpoint",
    # escalation: one fixed reason per state, and the staff steps
    "call locked", "verify first", "guard lock engaged", "guard escalation requested", "guard escalation not queued",
    "escalation queued", "escalation offered", "escalation connecting", "escalation live", "escalation returned",
    "escalation unstaffed", "escalation closed", "escalation transferred", "escalation transfer refused", "escalation transfer repeat", "escalation offer accepted", "escalation offer declined",
    "escalation wrap-up saved", "escalation person turn", "no such person turn", "person turn not current", "summary off", "summary refused", "jobs unavailable", "job gone", "seq repeat", "escalation handed back", "staff ended call", "monitor started", "monitor stopped", "escalation taken over", "take-over refused", "own call unlock refused", "call not monitorable", "no human agent", "monitor limit", "escalation state restored", "routing mode changed",
    # observer and supervisor interventions, staff reviews (human in the loop)
    "coach note stored", "coach limit", "coach too soon", "review open", "waiting for a person", "observer end", "observer flag",
    "observer redirect", "observer lock", "intervention not allowed", "evidence invalid", "evidence stale", "evidence does not back it", "no person to ask", "review pending", "review opened", "review claimed", "review approved", "review edited", "review rejected",
    "review timeout", "review cancelled", "review abandoned", "review superseded", "callback needed", "review not claimable",
    "review stale", "review not open", "not an approver", "edit not allowed",
    # take-over of an AI-handled call, the structured hand-back, a field correction (HITL phases 3 and 4)
    "person on call", "take-over claimed", "handed back with summary", "take-over closed",
    "field corrected", "detail corrected", "fix not allowed", "fix stale", "fix limit", "already confirmed", "not at confirm",
    "answer log unavailable", "no escalation to cancel", "not offered to you", "move not allowed", "not your team", "not assigned",
    # call-state body limit and flow line
    "body_too_large", "line unavailable", "no flow", "stored flow failed verification", "not a worker event", "transcript", "stale position", "not the current step", "already frozen", "invalid query", "staff access unavailable",
    # edge limits
    "origin", "rate_limit", "client_cap", "peer_cap", "concurrent_cap", "escalation limit",
    # chat message refusals (call.chat_send)
    "rate", "too_long", "session_cap", "pin_or_card", "not_chat", "ended", "nothing asked", "not a clip",  # the last two: call.chat_voice (no open ask; a bad PCM clip)
    # library and chain
    "wrong audience", "identity not allowed", "wrong listener", "role not allowed", "unknown action", "policy error",
    "identity_mismatch", "identity_mismatch: expected {identity}",
    "audit unavailable", "new participant; verification dropped", "allowed", "denied by rule", "no policy decision", "missing credential", "chain broken", "listener mismatch",
    # routing
    "route skill match", "route skill fallback", "route no skill needed", "route no agent",
    "route scored skill match", "route scored skill fallback", "route scored no skill needed",
    "route history short skill match", "route history short skill fallback", "route history short no skill needed",
    # studio store and lifecycle
    "created", "updated", "submitted", "validation failed", "gate passed", "gate failed", "approved", "rejected",
    "activated", "superseded", "rolled back", "retired", "disabled", "kill switch on", "kill switch off", "published",
    "publish failed", "bound", "rebound", "unbound", "self approval refused", "second approver required",
    "cosign required", "stale hash", "stale revision", "step-up required", "not permitted", "promoted to test", "not in test", "not in this step",
    # studio: an admin policy narrowed a code-level allow (synapse/studio/blocks/policy.py)
    # studio permission conditions (synapse/studio/conditions.py)
    "not a built-in edit", "not your draft", "impact not seen", "reason code not allowed", "not your session",
    "narrowed: tier too low", "narrowed: call limit", "narrowed: not permitted", "narrowed: outside hours",
    # knowledge document ingest (synapse/knowledge/docparse.py)
    "ingested", "unsupported type", "too large", "too many pages", "encrypted", "corrupt", "archive too large", "already exists", "invalid document", "invalid name", "write failed",
    # studio assistant tool calls (synapse/studio/assistant/tools.py)
    "refused", "off list", "misuse",
    # connector tool calls (synapse/workers/connector_tools.py)
    "tool_ok", "tool_inactive", "tool_state_unreadable", "tool_bad_params", "tool_failed", "tool_tier", "tool_cap", "tool_denied",
    "tool_config_invalid", "tool_not_in_step", "tool_no_flow",
    "tool_unavailable", "tool_breaker_open", "tool_bad_shape", "tool_gate_unavailable",
    # the per-connector breaker in call-state (synapse/callstate/breaker.py): one row per state change
    "breaker open", "breaker opened", "breaker closed", "breaker half open",
    # a voice turn the caller did not hear as the model meant it (synapse/workers/common.py turn_faults)
    "output_filtered", "first_token_deadline", "model_failed",
    # a long call's context rebuilt or handed to a person (synapse/workers/compaction.py)
    "context_budget", "context_overflow", "context_limit", "summary_failed", "summary_withheld",
    # why a call ended (synapse/callstate/store.py END_REASONS; "expired" is above): the chain's call.end row
    "hangup", "caller_left", "goodbye", "lapse", "turn_limit", "no_colleague", "flow_end", "agent_fault", "observer_end", "staff_end", "closed",
    # studio job queue (synapse/studio/jobs.py): one row per transition
    "job queued", "job claimed", "job reclaimed", "job said", "job limit", "job unavailable", "job ended", "job done", "job abandoned",
]


def _compile(template: str) -> re.Pattern[str]:
    parts = re.split(r"\{(\w+)\}", template)  # literal, slot, literal, ...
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
