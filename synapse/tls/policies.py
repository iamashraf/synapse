"""Which identity may call which route. Keys are "<METHOD> <route path>" or "MOUNT <path>". Standard library only.

`browser` is the principal of the browser-facing listener, which has no client certificate. "*" is any CA-issued identity.
"""

from synapse.pki.spec import AGENTS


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
    "POST /calls/{call_id}/end": {"browser", *AGENTS},
    "GET /calls/{call_id}/state": {*AGENTS, "memory", "knowledge"},
    "GET /calls/{call_id}/record": AGENTS,
    "POST /calls/{call_id}/handoff": AGENTS,
    "POST /calls/{call_id}/joined": AGENTS,
    "POST /calls/{call_id}/caller_joined": AGENTS,
    "POST /calls/{call_id}/closed": AGENTS,
    "POST /calls/{call_id}/action/list_cards": AGENTS,
    "POST /calls/{call_id}/action/connector_call": AGENTS,
    "POST /calls/{call_id}/action/connector_result": AGENTS,
    "POST /calls/{call_id}/action/request_freeze": AGENTS,
    "POST /calls/{call_id}/action/confirm_freeze": AGENTS,
    "POST /calls/{call_id}/action/freeze_card": AGENTS,
    **{f"POST /calls/{{call_id}}/action/{n}": AGENTS for n in ("get_balance", "list_transactions", "open_dispute", "request_order_card", "confirm_order_card", "order_card")},
    "POST /calls/{call_id}/caller_joined": AGENTS,
    "POST /calls/{call_id}/closed": AGENTS,
    **{route: AGENTS for route in FLOW_ROUTES},
    "POST /calls/{call_id}/transcript": AGENTS,
    "POST /calls/{call_id}/guard_flag": AGENTS,
    "POST /calls/{call_id}/transcript/{seq}/cut": AGENTS,
    "PATCH /calls/{call_id}/transcript/{seq}": AGENTS,
    "POST /calls/{call_id}/speaking": AGENTS,
    "POST /calls/{call_id}/partial": AGENTS,
    "PUT /calls/{call_id}/summary": AGENTS,
    "PUT /calls/{call_id}/recall": AGENTS,
    "GET /calls/{call_id}/chat/inbound": AGENTS,
    "POST /calls/{call_id}/chat/inbound/ack": AGENTS,
    "POST /calls/{call_id}/voice-leg": {"browser"},
    "POST /calls/{call_id}/token": {"browser"},
    "POST /calls/{call_id}/voice/forget": {"browser"},
    "POST /calls/{call_id}/messages": {"browser"},
    "GET /calls/{call_id}/chat/stream": {"browser"},
    "GET /calls/{call_id}/transcript/export": {"browser"},
    "POST /calls/{call_id}/chat-leg": {"browser"},
    "GET /calls/{call_id}/caller/verification": {"browser"},
    "POST /calls/{call_id}/feedback": {"browser"},
    "GET /staff/bank/counts": {"e2e"},
    "GET /staff/calls": {"console"},
    "GET /staff/calls/{call_id}": {"console"},
    "GET /staff/calls/{call_id}/actions": {"console"},
    "GET /staff/calls/{call_id}/refusals": {"console"},
    "GET /staff/calls/{call_id}/explain": {"console"},
    "GET /staff/refusals": {"console"},
    "GET /staff/prompts/usage": {"console"},
    "GET /staff/health/calls": {"console"},
    "GET /staff/connectors/breakers": {"console"},
    "GET /staff/calls/{call_id}/state": {"console", "e2e"},
    "GET /staff/customers/{customer_id}/voice": {"console", "e2e"},
    "GET /staff/voice/summary": {"console", "e2e"},
    "GET /staff/customers/{customer_id}/locks": {"console"},
    "POST /staff/customers/ref": {"console"},  # the ref store: its audit rows and the audit page's resolve (audit.read)
    "GET /staff/events": {"console", "observer"},
    "POST /calls/{call_id}/signals": {"observer"},  # the observer service: fixed-enum signals, intervention proposals, verdicts, coverage, the post-call review
    "POST /calls/{call_id}/interventions": {"observer"},
    "POST /calls/{call_id}/turns/{turn}/verdict": {"observer"},
    "POST /calls/{call_id}/coverage": {"observer"},
    "GET /calls/{call_id}/review-input": {"observer"},
    "POST /calls/{call_id}/post-call-review": {"observer"},
    "POST /staff/calls/{call_id}/coach": {"console"},
    "GET /calls/{call_id}/review": AGENTS,
    "POST /calls/{call_id}/review/cancel": AGENTS,
    "GET /staff/approvals": {"console"},
    "POST /staff/approvals/{rid}/claim": {"console"},
    "POST /staff/approvals/{rid}/decide": {"console"},
    "GET /staff/calls/{call_id}/correction": {"console"},
    "POST /staff/calls/{call_id}/correct": {"console"},
    "POST /staff/flows/reload": {"console"},
    "GET /staff/flows/adopted": {"console"},
    "POST /calls/{call_id}/voice/verify": AGENTS,
    "POST /calls/{call_id}/dob": AGENTS,
    "POST /calls/{call_id}/reset_verification": AGENTS,
    "POST /calls/{call_id}/voice/enrol": AGENTS,
    "DELETE /calls/{call_id}/voiceprint": AGENTS,
    "POST /calls/{call_id}/forget": AGENTS,
    "POST /calls/{call_id}/chat/verify/start": AGENTS,
    "POST /calls/{call_id}/chat/verify/code": AGENTS,
    "GET /staff/simulator/phone/{call_id}": {"console"},  # demo only: policy_for drops it while the route is absent
    "POST /calls/{call_id}/caller/chat/verify/start": {"browser"},  # the caller page's chat verify; only with SYNAPSE_CHAT_VERIFY=1, policy_for drops it otherwise
    "POST /calls/{call_id}/caller/chat/verify/code": {"browser"},
    "POST /calls/{call_id}/chat/voice": {"browser"},  # a spoken answer to the chat gate's ask; only with SYNAPSE_CHAT_VERIFY=1, policy_for drops it otherwise
    "GET /calls/{call_id}/caller/demo-phone": {"browser"},  # demo only (SYNAPSE_SIMULATOR=1); policy_for drops it while the route is absent
    "POST /calls/{call_id}/chat/expect": AGENTS,  # only with SYNAPSE_CHAT_VERIFY=1; policy_for drops it otherwise
    "POST /admin/customers/{customer_id}/forget": {"retention", "console"},  # console: the superuser-only erasure page (erasure.run)
    "POST /admin/customers/{customer_id}/dob_unlock": {"retention", "console"},  # console: the supervisor's lock page (customers.unlock)
    "POST /admin/customers/{customer_id}/pin_unlock": {"retention", "console"},
    "POST /calls/{call_id}/escalate": AGENTS,  # the escalation routes exist only with ESCALATION_HUMANS=1; policy_for drops them otherwise
    "POST /calls/{call_id}/escalation/cancel": AGENTS,
    "POST /calls/{call_id}/escalation/media": AGENTS,
    "GET /calls/{call_id}/directives": AGENTS,
    **{route: {"console"} for route in (
        "PUT /staff/presence", "POST /staff/heartbeat", "POST /staff/leaving", "POST /staff/wrapup", "GET /staff/escalations/offers", "GET /staff/escalations/mine", "GET /staff/escalations/handled", "GET /staff/monitor",
        "POST /staff/calls/{call_id}/monitor", "DELETE /staff/calls/{call_id}/monitor", "POST /staff/calls/{call_id}/take_over", "GET /staff/escalations/aside", "POST /staff/calls/{call_id}/monitor/renew",
        "POST /staff/escalations/{eid}/accept", "POST /staff/escalations/{eid}/decline", "POST /staff/escalations/{eid}/say", "POST /staff/escalations/{eid}/hand_back", "POST /staff/escalations/{eid}/end_call",
        "GET /staff/routing/mode", "PUT /staff/routing/mode", "GET /staff/escalations/{eid}/transfer_targets", "POST /staff/escalations/{eid}/transfer")},
    "GET /healthz": {"*"},
    "GET /demo/simulator": {"console"},  # demo seed only; policy_for drops it while the route is absent
    "POST /test/reset_bank": {"e2e"},  # test posture only; policy_for drops it while the route is absent
})

MEMORY = _table({
    "GET /calls/{call_id}/memory": AGENTS,
    "POST /calls/{call_id}/memory": AGENTS,
    "DELETE /calls/{call_id}/memory": AGENTS,
    "PUT /calls/{call_id}/checkpoint": AGENTS,
    "GET /calls/{call_id}/checkpoint": AGENTS,
    "GET /calls/{call_id}/recall": AGENTS,
    "POST /jobs/claim": AGENTS,  # the post-call extractor in the agent worker's main process; the job token is checked too
    "POST /jobs/{call_id}/result": AGENTS,
    "DELETE /customers/{customer_id}/memory": {"callstate", "retention"},
    "GET /healthz": {"*"},
})

KNOWLEDGE = _table({
    "POST /search": AGENTS,
    "POST /answers": AGENTS,
    "GET /answers": {"console"},   # the console's read-only answers page; no other identity
    "GET /answers/misses": {"console"},   # counts by reason and tag for the console's insights read
    "GET /answers/{answer_id}": {"console"},
    "POST /answers/{answer_id}/review": {"console"},   # a supervisor's verdict; the write bearer on top (KNOWLEDGE_WRITE_TOKEN_FILE)
    "GET /documents": {"console"},   # the documents page: console only; a bearer on top (KNOWLEDGE_WRITE_TOKEN_FILE)
    "GET /documents/{doc_id}": {"console"},
    "POST /documents": {"console"},
    "POST /documents/{doc_id}/approve": {"console"},
    "DELETE /documents/{doc_id}": {"console"},
    "POST /documents/{doc_id}/withdraw": {"console"},   # an admin withdraws an approved upload; the write bearer on top
    "GET /healthz": {"*"},
})

TTS = _table({
    "POST /v1/audio/speech": AGENTS,
    "GET /v1/models": AGENTS,
    "GET /healthz": {"*"},
})

STT = _table({
    "POST /v1/audio/transcriptions": {"agent", "console"},  # console: builder voice input (synapse/console/transcribe_api.py), nothing else
    "GET /v1/models": {"agent", "ops"},
})
