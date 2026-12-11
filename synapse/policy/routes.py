"""The route tables: one RouteSpec per route, keyed like the mTLS identity tables in synapse/tls/policies.py ("<METHOD> <route path>", "MOUNT <path>")."""
from dataclasses import dataclass


@dataclass(frozen=True)
class RouteSpec:
    action: str  # the policy action id the route is decided under
    listeners: frozenset[str]  # "public" and/or "internal"
    static: bool = False  # decided by the guard itself (no handler, no credential)


_P, _I = frozenset({"public"}), frozenset({"internal"})

CALLSTATE_ROUTES: dict[str, RouteSpec] = {
    "POST /calls": RouteSpec("call.create", _P),
    "POST /calls/{call_id}/verify": RouteSpec("call.verify", _P),
    "POST /calls/{call_id}/end": RouteSpec("call.end", _P | _I),
    "GET /calls/{call_id}/state": RouteSpec("call.read_state", _I),
    "GET /calls/{call_id}/record": RouteSpec("call.read_record", _I),
    "POST /calls/{call_id}/caller_joined": RouteSpec("call.caller_joined", _I),
    "POST /calls/{call_id}/closed": RouteSpec("call.closed", _I),
    "POST /calls/{call_id}/handoff": RouteSpec("call.handoff", _I),
    "POST /calls/{call_id}/joined": RouteSpec("call.joined", _I),
    **{f"POST /calls/{{call_id}}/action/{n}": RouteSpec(f"bank.{n}", _I)
       for n in ("list_cards", "request_freeze", "confirm_freeze", "freeze_card", "get_balance", "list_transactions", "request_dispute", "confirm_dispute", "open_dispute",
                 "request_order_card", "confirm_order_card", "order_card")},
    "POST /calls/{call_id}/action/connector_call": RouteSpec("tool.connector_call", _I),
    "POST /calls/{call_id}/action/connector_result": RouteSpec("tool.connector_result", _I),
    "GET /calls/{call_id}/tool-check": RouteSpec("tool.check", _I),
    "POST /calls/{call_id}/action/tool_write": RouteSpec("tool.write", _I),
    "POST /calls/{call_id}/action/tool_confirm": RouteSpec("tool.confirm", _I),
    "POST /calls/{call_id}/tool-event": RouteSpec("tool.event", _I),
    "POST /calls/{call_id}/voice/verify": RouteSpec("call.voice_verify", _I),
    "POST /calls/{call_id}/dob": RouteSpec("call.dob_verify", _I),
    "POST /calls/{call_id}/reset_verification": RouteSpec("call.reset_verification", _I),
    "POST /calls/{call_id}/voice/enrol": RouteSpec("call.voice_enrol", _I),
    "DELETE /calls/{call_id}/voiceprint": RouteSpec("call.forget_voiceprint", _I),
    "POST /calls/{call_id}/forget": RouteSpec("call.forget_me", _I),
    "POST /calls/{call_id}/forget/confirm": RouteSpec("call.forget_confirm", _I),  # the caller's yes, recorded before either forget
    "POST /calls/{call_id}/chat/verify/start": RouteSpec("call.chat_verify_start", _I),
    "POST /calls/{call_id}/chat/verify/code": RouteSpec("call.chat_verify_code", _I),
    "GET /calls/{call_id}/flow": RouteSpec("call.flow_read", _I),
    "GET /calls/{call_id}/flow/graph": RouteSpec("call.flow_graph_read", _I),
    "POST /calls/{call_id}/flow/event": RouteSpec("call.flow_event", _I),
    "POST /calls/{call_id}/flow/turn": RouteSpec("call.flow_turn", _I),
    "POST /calls/{call_id}/flow/entered": RouteSpec("call.flow_entered", _I),
    "POST /calls/{call_id}/flow/spoken": RouteSpec("call.flow_spoken", _I),
    "POST /calls/{call_id}/flow/hold": RouteSpec("call.flow_hold", _I),
    "POST /calls/{call_id}/guard_flag": RouteSpec("call.guard_flag", _I),
    "POST /calls/{call_id}/transcript": RouteSpec("call.transcript_write", _I),
    "POST /calls/{call_id}/transcript/{seq}/cut": RouteSpec("call.transcript_write", _I),
    "PATCH /calls/{call_id}/transcript/{seq}": RouteSpec("call.transcript_write", _I),
    "POST /calls/{call_id}/speaking": RouteSpec("call.transcript_live", _I),
    "POST /calls/{call_id}/partial": RouteSpec("call.transcript_live", _I),
    "PUT /calls/{call_id}/summary": RouteSpec("call.summary_write", _I),
    "POST /calls/{call_id}/rating": RouteSpec("call.rating_write", _I),
    "PUT /calls/{call_id}/recall": RouteSpec("call.recall_write", _I),
    "GET /calls/{call_id}/chat/inbound": RouteSpec("call.chat_read", _I),
    "POST /calls/{call_id}/chat/inbound/ack": RouteSpec("call.chat_ack", _I),
    "POST /calls/{call_id}/voice-leg": RouteSpec("call.voice_leg", _P),
    "POST /calls/{call_id}/token": RouteSpec("call.token_refresh", _P),
    "POST /calls/{call_id}/voice/forget": RouteSpec("call.voice_forget", _P),
    "POST /calls/{call_id}/messages": RouteSpec("call.chat_send", _P),
    "GET /calls/{call_id}/chat/stream": RouteSpec("call.chat_stream", _P),
    "GET /calls/{call_id}/transcript/export": RouteSpec("call.transcript_export", _P),
    "POST /calls/{call_id}/chat-leg": RouteSpec("call.chat_leg", _P),
    "GET /calls/{call_id}/caller/verification": RouteSpec("call.caller_verification", _P),
    "POST /calls/{call_id}/feedback": RouteSpec("call.feedback", _P),
    # staff routes are decided by the guard on the peer's identity alone (the staff token is the route's own check)
    "GET /staff/bank/counts": RouteSpec("staff.bank_counts", _I, static=True),
    "GET /staff/calls": RouteSpec("staff.calls_list", _I, static=True),
    "GET /staff/calls/{call_id}": RouteSpec("staff.call_read", _I, static=True),
    "GET /staff/calls/{call_id}/actions": RouteSpec("staff.call_actions_read", _I, static=True),
    "GET /staff/calls/{call_id}/refusals": RouteSpec("staff.refusals_read", _I, static=True),
    "GET /staff/calls/{call_id}/explain": RouteSpec("staff.call_explain_read", _I, static=True),
    "GET /staff/refusals": RouteSpec("staff.refusals_read", _I, static=True),
    "GET /staff/prompts/usage": RouteSpec("staff.prompt_usage_read", _I, static=True),
    "GET /staff/health/calls": RouteSpec("staff.health_calls_read", _I, static=True),
    "GET /staff/connectors/breakers": RouteSpec("staff.breakers_read", _I, static=True),
    "GET /staff/calls/{call_id}/state": RouteSpec("staff.call_state_read", _I, static=True),
    "GET /staff/events": RouteSpec("staff.events_read", _I, static=True),
    "POST /calls/{call_id}/signals": RouteSpec("staff.signal_write", _I, static=True),  # the observer identity only
    "POST /calls/{call_id}/interventions": RouteSpec("staff.intervention_write", _I, static=True),  # the observer identity only
    "POST /calls/{call_id}/turns/{turn}/verdict": RouteSpec("staff.verdict_write", _I, static=True),  # the observer identity only
    "POST /calls/{call_id}/coverage": RouteSpec("staff.coverage_write", _I, static=True),  # the observer identity only
    "GET /calls/{call_id}/review-input": RouteSpec("staff.review_input_read", _I, static=True),  # the observer identity only
    "POST /calls/{call_id}/post-call-review": RouteSpec("staff.post_call_review_write", _I, static=True),  # the observer identity only
    "POST /staff/calls/{call_id}/coach": RouteSpec("staff.coach", _I, static=True),  # the console identity; X-Staff-Role supervisor
    "GET /calls/{call_id}/review": RouteSpec("call.review_read", _I),  # the call's worker: its hold reads the review
    "POST /calls/{call_id}/review/cancel": RouteSpec("call.review_cancel", _I),  # the call's worker: the caller's cancel phrase
    "GET /staff/approvals": RouteSpec("staff.approvals_read", _I, static=True),  # the console identity; X-Staff-User, X-Staff-Role
    "POST /staff/approvals/{rid}/claim": RouteSpec("staff.approval_claim", _I, static=True),
    "POST /staff/approvals/{rid}/decide": RouteSpec("staff.approval_decide", _I, static=True),
    "GET /staff/calls/{call_id}/correction": RouteSpec("staff.correction_read", _I, static=True),  # the console identity; X-Staff-User, X-Staff-Role
    "POST /staff/calls/{call_id}/correct": RouteSpec("staff.field_fix", _I, static=True),
    "GET /staff/flows/adopted": RouteSpec("staff.flows_adopted", _I, static=True),
    "POST /staff/flows/reload": RouteSpec("staff.flows_reload", _I, static=True),
    "GET /staff/customers/{customer_id}/voice": RouteSpec("staff.voice_status", _I, static=True),  # opt-in status only
    "GET /staff/voice/summary": RouteSpec("staff.voice_summary", _I, static=True),  # aggregate counts only
    "GET /staff/customers/{customer_id}/locks": RouteSpec("staff.customer_locks", _I, static=True),  # two booleans, the console only
    "POST /staff/customers/ref": RouteSpec("staff.customer_ref", _I, static=True),  # id to opaque ref and back, the console only
    "POST /admin/customers/{customer_id}/forget": RouteSpec("staff.customer_forget", _I, static=True),  # retention, and the console (superuser erasure page, P33)
    "POST /admin/customers/{customer_id}/dob_unlock": RouteSpec("staff.dob_unlock", _I, static=True),  # retention and the console (P34)
    "POST /admin/customers/{customer_id}/pin_unlock": RouteSpec("staff.pin_unlock", _I, static=True),  # same identities
    "MOUNT /": RouteSpec("page.read", _P, static=True),
    "MOUNT /sdk": RouteSpec("page.read", _P, static=True),
    "GET /healthz": RouteSpec("health.read", _I, static=True),
}
# present only with ESCALATION_HUMANS=1 (create_app adds them with the routes); worker routes by the call's worker token, staff routes by the guard on the console's identity
ESCALATION_ROUTES: dict[str, RouteSpec] = {
    "POST /calls/{call_id}/escalate": RouteSpec("escalation.raise", _I),
    "POST /calls/{call_id}/escalation/cancel": RouteSpec("escalation.cancel", _I),
    "GET /calls/{call_id}/directives": RouteSpec("escalation.read", _I),
    "POST /calls/{call_id}/escalation/media": RouteSpec("escalation.media", _I),  # the call's worker relays the staff audio track; the owner's identity is checked in the handler
    **{k: RouteSpec(a, _I, static=True) for k, a in {
        "PUT /staff/presence": "staff.presence_set", "POST /staff/heartbeat": "staff.heartbeat", "POST /staff/leaving": "staff.leaving",
        "POST /staff/wrapup": "staff.wrapup", "GET /staff/escalations/offers": "staff.offers_read", "GET /staff/escalations/mine": "staff.escalation_mine", "GET /staff/escalations/handled": "staff.escalations_handled", "GET /staff/monitor": "staff.monitor_read",
        "POST /staff/escalations/{eid}/accept": "staff.escalation_accept", "POST /staff/escalations/{eid}/decline": "staff.escalation_decline",
        "POST /staff/escalations/{eid}/say": "staff.escalation_say", "POST /staff/escalations/{eid}/hand_back": "staff.escalation_hand_back",
        "POST /staff/escalations/{eid}/end_call": "staff.escalation_end_call",
        "POST /staff/calls/{call_id}/monitor": "staff.monitor_start", "DELETE /staff/calls/{call_id}/monitor": "staff.monitor_stop",
        "POST /staff/calls/{call_id}/take_over": "staff.take_over", "POST /staff/calls/{call_id}/end": "staff.call_end",
        "GET /staff/escalations/aside": "staff.escalation_aside", "POST /staff/calls/{call_id}/monitor/renew": "staff.monitor_renew",
        "GET /staff/routing/mode": "staff.routing_mode_read", "PUT /staff/routing/mode": "staff.routing_mode_set",
        "GET /staff/escalations/{eid}/transfer_targets": "staff.transfer_targets", "POST /staff/escalations/{eid}/transfer": "staff.escalation_transfer"}.items()},
}
KNOWLEDGE_ROUTES: dict[str, RouteSpec] = {
    "GET /answers": RouteSpec("knowledge.answers_read", _I, static=True),  # the console identity only
    "GET /answers/misses": RouteSpec("knowledge.answers_read", _I, static=True),
    "GET /answers/{answer_id}": RouteSpec("knowledge.answers_read", _I, static=True),
    "POST /answers/{answer_id}/review": RouteSpec("knowledge.answers_review", _I, static=True),  # the console identity only, and the write bearer on top
    "GET /documents": RouteSpec("knowledge.documents_read", _I, static=True),  # the console identity only, and a write bearer on top
    "GET /documents/{doc_id}": RouteSpec("knowledge.documents_read", _I, static=True),
    "POST /documents": RouteSpec("knowledge.documents_write", _I, static=True),
    "POST /documents/{doc_id}/approve": RouteSpec("knowledge.documents_write", _I, static=True),
    "DELETE /documents/{doc_id}": RouteSpec("knowledge.documents_write", _I, static=True),
    "POST /documents/{doc_id}/withdraw": RouteSpec("knowledge.documents_write", _I, static=True),
}
