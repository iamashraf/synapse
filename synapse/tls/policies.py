"""Which identity may call which route. Keys are "<METHOD> <route path>" or "MOUNT <path>". Standard library only.

`browser` is the principal of the browser-facing listener, which has no client certificate. "*" is any CA-issued identity.
"""


def _table(rows: dict[str, set[str]]) -> dict[str, frozenset[str]]:
    return {key: frozenset(who) for key, who in rows.items()}


FLOW_ROUTES = (  # the worker's flow routes of call-state, for the agent only
    "GET /calls/{call_id}/flow",
    "GET /calls/{call_id}/flow/graph",  # the console will read this one later; the agent only for now
    "POST /calls/{call_id}/flow/event",
    "POST /calls/{call_id}/flow/turn",
    "POST /calls/{call_id}/flow/entered",
    "POST /calls/{call_id}/flow/spoken",
    "POST /calls/{call_id}/flow/hold",
)

CALLSTATE = _table({
    "POST /calls": {"browser"},
    "POST /calls/{call_id}/verify": {"browser"},
    "MOUNT /sdk": {"browser"},
    "MOUNT /": {"browser"},
    "POST /calls/{call_id}/end": {"browser", "agent"},
    "GET /calls/{call_id}/state": {"agent", "memory", "knowledge"},
    "GET /calls/{call_id}/record": {"agent"},
    "POST /calls/{call_id}/handoff": {"agent"},
    "POST /calls/{call_id}/joined": {"agent"},
    "POST /calls/{call_id}/caller_joined": {"agent"},
    "POST /calls/{call_id}/closed": {"agent"},
    "POST /calls/{call_id}/action/list_cards": {"agent"},
    "POST /calls/{call_id}/action/connector_call": {"agent"},
    "POST /calls/{call_id}/action/request_freeze": {"agent"},
    "POST /calls/{call_id}/action/confirm_freeze": {"agent"},
    "POST /calls/{call_id}/action/freeze_card": {"agent"},
    **{f"POST /calls/{{call_id}}/action/{n}": {"agent"} for n in ("get_balance", "list_transactions", "open_dispute", "request_order_card", "confirm_order_card", "order_card")},
    "POST /calls/{call_id}/caller_joined": {"agent"},
    "POST /calls/{call_id}/closed": {"agent"},
    **{route: {"agent"} for route in FLOW_ROUTES},
    "POST /calls/{call_id}/transcript": {"agent"},
    "POST /calls/{call_id}/guard_flag": {"agent"},
    "POST /calls/{call_id}/transcript/{seq}/cut": {"agent"},
    "PATCH /calls/{call_id}/transcript/{seq}": {"agent"},
    "POST /calls/{call_id}/speaking": {"agent"},
    "GET /calls/{call_id}/chat/inbound": {"agent"},
    "POST /calls/{call_id}/chat/inbound/ack": {"agent"},
    "POST /calls/{call_id}/voice-leg": {"browser"},
    "POST /calls/{call_id}/voice/forget": {"browser"},
    "POST /calls/{call_id}/messages": {"browser"},
    "GET /calls/{call_id}/chat/stream": {"browser"},
    "GET /calls/{call_id}/transcript/export": {"browser"},
    "POST /calls/{call_id}/chat-leg": {"browser"},
    "POST /calls/{call_id}/feedback": {"browser"},
    "GET /staff/bank/counts": {"e2e"},
    "GET /staff/calls": {"console"},
    "GET /staff/calls/{call_id}": {"console"},
    "GET /staff/calls/{call_id}/state": {"console", "e2e"},
    "GET /staff/customers/{customer_id}/voice": {"console", "e2e"},
    "GET /staff/voice/summary": {"console", "e2e"},
    "GET /staff/events": {"console", "observer"},
    "POST /calls/{call_id}/signals": {"observer"},  # the observer service writes a fixed-enum signal; nothing else of call-state
    "POST /staff/flows/reload": {"console"},
    "GET /staff/flows/adopted": {"console"},
    "POST /calls/{call_id}/voice/verify": {"agent"},
    "POST /calls/{call_id}/dob": {"agent"},
    "POST /calls/{call_id}/reset_verification": {"agent"},
    "POST /calls/{call_id}/voice/enrol": {"agent"},
    "DELETE /calls/{call_id}/voiceprint": {"agent"},
    "POST /calls/{call_id}/forget": {"agent"},
    "POST /calls/{call_id}/chat/verify/start": {"agent"},
    "POST /calls/{call_id}/chat/verify/code": {"agent"},
    "GET /staff/simulator/phone/{call_id}": {"console"},  # demo only: policy_for drops it while the route is absent
    "POST /calls/{call_id}/caller/chat/verify/start": {"browser"},  # the caller page's chat verify; only with SYNAPSE_CHAT_VERIFY=1, policy_for drops it otherwise
    "POST /calls/{call_id}/caller/chat/verify/code": {"browser"},
    "GET /calls/{call_id}/caller/demo-phone": {"browser"},  # demo only (SYNAPSE_SIMULATOR=1); policy_for drops it while the route is absent
    "POST /calls/{call_id}/chat/expect": {"agent"},  # only with SYNAPSE_CHAT_VERIFY=1; policy_for drops it otherwise
    "POST /admin/customers/{customer_id}/forget": {"retention", "console"},  # console: the superuser-only erasure page (erasure.run); dob_unlock stays retention only
    "POST /admin/customers/{customer_id}/dob_unlock": {"retention"},
    "POST /calls/{call_id}/escalate": {"agent"},  # the escalation routes exist only with ESCALATION_HUMANS=1; policy_for drops them otherwise
    "POST /calls/{call_id}/escalation/cancel": {"agent"},
    "POST /calls/{call_id}/escalation/media": {"agent"},
    "GET /calls/{call_id}/directives": {"agent"},
    **{route: {"console"} for route in (
        "PUT /staff/presence", "POST /staff/heartbeat", "POST /staff/wrapup", "GET /staff/escalations/offers", "GET /staff/escalations/mine", "GET /staff/monitor",
        "POST /staff/calls/{call_id}/monitor", "DELETE /staff/calls/{call_id}/monitor", "GET /staff/escalations/aside", "POST /staff/calls/{call_id}/monitor/renew",
        "POST /staff/escalations/{eid}/accept", "POST /staff/escalations/{eid}/decline", "POST /staff/escalations/{eid}/say", "POST /staff/escalations/{eid}/hand_back",
        "GET /staff/routing/mode", "PUT /staff/routing/mode")},
    "GET /healthz": {"*"},
    "GET /demo/simulator": {"console"},  # demo seed only; policy_for drops it while the route is absent
    "POST /test/reset_bank": {"e2e"},  # test posture only; policy_for drops it while the route is absent
})

MEMORY = _table({
    "GET /calls/{call_id}/memory": {"agent"},
    "POST /calls/{call_id}/memory": {"agent"},
    "DELETE /calls/{call_id}/memory": {"agent"},
    "PUT /calls/{call_id}/checkpoint": {"agent"},
    "GET /calls/{call_id}/checkpoint": {"agent"},
    "DELETE /customers/{customer_id}/memory": {"callstate", "retention"},
    "GET /healthz": {"*"},
})

KNOWLEDGE = _table({
    "POST /search": {"agent"},
    "POST /answers": {"agent"},
    "GET /answers": {"console"},   # the console's read-only answers page; no other identity
    "GET /answers/{answer_id}": {"console"},
    "GET /documents": {"console"},   # the documents page: console only; a bearer on top (KNOWLEDGE_WRITE_TOKEN_FILE)
    "GET /documents/{doc_id}": {"console"},
    "POST /documents": {"console"},
    "POST /documents/{doc_id}/approve": {"console"},
    "DELETE /documents/{doc_id}": {"console"},
    "GET /healthz": {"*"},
})

TTS = _table({
    "POST /v1/audio/speech": {"agent"},
    "GET /v1/models": {"agent"},
    "GET /healthz": {"*"},
})

STT = _table({
    "POST /v1/audio/transcriptions": {"agent"},
    "GET /v1/models": {"agent", "ops"},
})

RELAY = _table({
    "POST /v1/traces": {"agent", "callstate", "memory", "knowledge", "control"},
    "GET /healthz": {"*"},
})
