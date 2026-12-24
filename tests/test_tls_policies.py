"""Every route-policy table pinned whole. A track that adds a row updates this literal in the same commit: that is the point."""
from synapse.pki.spec import AGENTS, IDENTITIES
from synapse.tls import policies

A, B, W, C = {"agent"}, {"browser"}, {"*"}, {"console"}

BANK = {"agent", "mcp"}  # MCP slice 6: the server relays the bank actions with the worker's token
CALLSTATE = {
    "POST /calls": B,
    "POST /calls/{call_id}/verify": B,
    "MOUNT /sdk": B,
    "MOUNT /": B,
    "POST /calls/{call_id}/end": {"browser", "agent"},
    "GET /calls/{call_id}/state": {"agent", "memory", "knowledge"},
    "GET /calls/{call_id}/record": A,
    "POST /calls/{call_id}/handoff": A,
    "POST /calls/{call_id}/joined": A,
    "POST /calls/{call_id}/caller_joined": A,
    "POST /calls/{call_id}/closed": A,
    "POST /calls/{call_id}/action/list_cards": BANK,
    "POST /calls/{call_id}/action/connector_call": A,
    "POST /calls/{call_id}/action/connector_result": A,
    "GET /calls/{call_id}/tool-check": {"mcp"},
    "POST /calls/{call_id}/action/tool_write": A,
    "POST /calls/{call_id}/action/tool_confirm": A,
    "POST /calls/{call_id}/tool-event": {"mcp"},
    "POST /calls/{call_id}/action/request_freeze": BANK,
    "POST /calls/{call_id}/action/confirm_freeze": BANK,
    "POST /calls/{call_id}/action/freeze_card": BANK,
    **{f"POST /calls/{{call_id}}/action/{n}": BANK for n in ("get_balance", "list_transactions", "request_dispute", "confirm_dispute", "open_dispute", "request_order_card", "confirm_order_card", "order_card")},
    "GET /calls/{call_id}/flow": A,
    "GET /calls/{call_id}/flow/graph": A,
    "POST /calls/{call_id}/flow/event": A,
    "POST /calls/{call_id}/flow/turn": A,
    "POST /calls/{call_id}/flow/entered": A,
    "POST /calls/{call_id}/flow/spoken": A,
    "POST /calls/{call_id}/flow/hold": A,
    "POST /calls/{call_id}/transcript": A,
    "POST /calls/{call_id}/guard_flag": A,
    "POST /calls/{call_id}/transcript/{seq}/cut": A,
    "PATCH /calls/{call_id}/transcript/{seq}": A,
    "POST /calls/{call_id}/speaking": A,
    "POST /calls/{call_id}/partial": A,
    "PUT /calls/{call_id}/summary": A,
    "POST /calls/{call_id}/rating": A,
    "PUT /calls/{call_id}/recall": A,
    "GET /calls/{call_id}/chat/inbound": A,
    "POST /calls/{call_id}/chat/inbound/ack": A,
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
    "GET /staff/calls": C,
    "GET /staff/calls/{call_id}": C,
    "GET /staff/calls/{call_id}/actions": C,
    "GET /staff/calls/{call_id}/explain": C,
    "GET /staff/calls/{call_id}/refusals": C,
    "GET /staff/refusals": C,
    "GET /staff/calls/{call_id}/state": {"console", "e2e"},
    "GET /staff/customers/{customer_id}/voice": {"console", "e2e"},
    "GET /staff/voice/summary": {"console", "e2e"},
    "GET /staff/customers/{customer_id}/locks": {"console"},
    "POST /staff/customers/ref": {"console"},
    "GET /staff/events": {"console", "observer"},
    "POST /calls/{call_id}/signals": {"observer"},
    "POST /calls/{call_id}/interventions": {"observer"},
    "POST /calls/{call_id}/turns/{turn}/verdict": {"observer"},
    "POST /calls/{call_id}/coverage": {"observer"},
    "GET /calls/{call_id}/review-input": {"observer"},
    "POST /calls/{call_id}/post-call-review": {"observer"},
    "POST /staff/calls/{call_id}/coach": C,
    "GET /calls/{call_id}/review": {"agent"},
    "POST /calls/{call_id}/review/cancel": {"agent"},
    "GET /staff/approvals": C,
    "POST /staff/approvals/{rid}/claim": C,
    "POST /staff/approvals/{rid}/decide": C,
    "GET /staff/calls/{call_id}/correction": C,
    "POST /staff/calls/{call_id}/correct": C,
    "POST /staff/calls/{call_id}/review-scores": C,
    "POST /staff/flows/reload": C,
    "GET /staff/flows/adopted": C,
    "GET /healthz": W,
    "POST /calls/{call_id}/chat/expect": {"agent"},
    "POST /calls/{call_id}/escalate": {"agent"},
    "POST /calls/{call_id}/escalation/cancel": {"agent"},
    "POST /calls/{call_id}/escalation/media": {"agent"},
    "GET /calls/{call_id}/directives": {"agent"},
    **{route: {"console"} for route in (
        "PUT /staff/presence", "POST /staff/heartbeat", "POST /staff/leaving", "POST /staff/wrapup", "GET /staff/escalations/offers", "GET /staff/monitor", "POST /staff/calls/{call_id}/monitor", "DELETE /staff/calls/{call_id}/monitor", "POST /staff/calls/{call_id}/take_over", "GET /staff/escalations/aside", "POST /staff/calls/{call_id}/monitor/renew",
        "POST /staff/escalations/{eid}/accept", "POST /staff/escalations/{eid}/decline", "POST /staff/escalations/{eid}/say", "POST /staff/escalations/{eid}/hand_back", "POST /staff/escalations/{eid}/end_call", "POST /staff/calls/{call_id}/end", "GET /staff/escalations/mine", "GET /staff/escalations/handled",
        "GET /staff/routing/mode", "PUT /staff/routing/mode", "GET /staff/routing", "PUT /staff/routing", "GET /staff/escalations/{eid}/transfer_targets", "POST /staff/escalations/{eid}/transfer")},
    "GET /demo/simulator": {"console"},
    "POST /test/reset_bank": {"e2e"},
    "POST /calls/{call_id}/voice/verify": A,
    "POST /calls/{call_id}/dob": A,
    "POST /calls/{call_id}/reset_verification": A,
    "POST /calls/{call_id}/voice/enrol": A,
    "DELETE /calls/{call_id}/voiceprint": A,
    "POST /calls/{call_id}/forget": A,
    "POST /calls/{call_id}/forget/confirm": A,
    "POST /calls/{call_id}/chat/verify/start": A,
    "POST /calls/{call_id}/chat/verify/code": A,
    "POST /calls/{call_id}/caller/chat/verify/start": B,
    "POST /calls/{call_id}/caller/chat/verify/code": B,
    "POST /calls/{call_id}/chat/voice": B,
    "GET /calls/{call_id}/caller/demo-phone": B,
    "GET /staff/prompts/usage": C,
    "GET /staff/health/calls": C,
    "GET /staff/connectors/breakers": C,
    "GET /staff/simulator/phone/{call_id}": C,
    "POST /admin/customers/{customer_id}/forget": {"retention", "console"},
    "POST /admin/customers/{customer_id}/dob_unlock": {"retention", "console"},
    "POST /admin/customers/{customer_id}/pin_unlock": {"retention", "console"},
}
MEMORY = {
    "GET /calls/{call_id}/memory": A,
    "POST /calls/{call_id}/memory": A,
    "DELETE /calls/{call_id}/memory": A,
    "PUT /calls/{call_id}/checkpoint": A,
    "GET /calls/{call_id}/checkpoint": A,
    "GET /calls/{call_id}/recall": A,
    "POST /jobs/claim": A,
    "POST /jobs/{call_id}/result": A,
    "DELETE /customers/{customer_id}/memory": {"callstate", "retention"},
    "GET /healthz": W,
}
KNOWLEDGE = {"POST /search": A, "POST /answers": A, "GET /answers": C, "GET /answers/misses": C, "GET /answers/{answer_id}": C, "POST /answers/{answer_id}/review": C,
             "GET /documents": C, "GET /documents/_sync/log": C, "GET /documents/_providers": C, "POST /documents/_sync/ack": C, "GET /documents/{doc_id}": C, "POST /documents": C, "POST /documents/{doc_id}/approve": C, "DELETE /documents/{doc_id}": C,
             "POST /documents/{doc_id}/withdraw": C, "POST /documents/{doc_id}/purge": C, "GET /documents/{doc_id}/purge": C, "GET /healthz": W}
TTS = {"POST /v1/audio/speech": A, "GET /v1/models": A, "GET /healthz": W}
STT = {"POST /v1/audio/transcriptions": {"agent", "console"}, "GET /v1/models": {"agent", "ops"}}
MCP = {"MOUNT /mcp": A, "GET /servers": C, "GET /healthz": W}
TTS_HOST = {"POST /v1/audio/speech": A, "GET /v1/models": {"agent", "ops"}}


WIDENED = ("CALLSTATE", "MEMORY", "KNOWLEDGE", "TTS", "MCP", "TTS_HOST")


def test_every_policy_table_is_pinned_whole():
    tables = {k for k, v in vars(policies).items() if k.isupper() and isinstance(v, dict)}
    assert tables == {"CALLSTATE", "MEMORY", "KNOWLEDGE", "TTS", "STT", "MCP", "TTS_HOST"}
    for name, pinned in (("CALLSTATE", CALLSTATE), ("MEMORY", MEMORY), ("KNOWLEDGE", KNOWLEDGE), ("TTS", TTS), ("STT", STT), ("MCP", MCP), ("TTS_HOST", TTS_HOST)):
        want = {k: frozenset(v) for k, v in pinned.items()}
        if name in WIDENED:
            want = {k: frozenset(v - {"agent"} | AGENTS) if "agent" in v else v for k, v in want.items()}
        assert getattr(policies, name) == want, name


def test_record_does_not_allow_the_browser():
    assert "browser" not in policies.CALLSTATE["GET /calls/{call_id}/record"]


def test_request_freeze_does_not_allow_anyone():
    assert "*" not in policies.CALLSTATE["POST /calls/{call_id}/action/request_freeze"]


def test_memory_write_is_agent_only():
    assert policies.MEMORY["POST /calls/{call_id}/memory"] == AGENTS


def test_every_route_the_caller_page_gateway_proxies_has_a_browser_row():
    """synapse/customer reaches call-state on the https browser listener (principal `browser`, no client certificate) under mTLS.
    The chat-verify and demo-phone routes are call-state's own caller-audience routes (/calls/{id}/caller/...), apart from the worker's
    chat-verify routes, which stay agent-only. No gap is left: a new proxied route without a browser row fails here."""
    from synapse.customer.routes_table import PROXIED
    owns = {"POST /calls", "GET /calls/{call_id}/chat/stream", "POST /calls/{call_id}/end", "POST /calls/{call_id}/feedback"}
    ups = {f"{m} {u.replace('{id}', '{call_id}')}" for m, _, u, _ in PROXIED} | owns
    missing = {k for k in ups if "browser" not in policies.CALLSTATE.get(k, ())}
    assert not missing, missing


def test_the_worker_chat_verify_rows_stay_agent_only_and_the_caller_rows_are_browser_only():
    for k in ("POST /calls/{call_id}/chat/verify/start", "POST /calls/{call_id}/chat/verify/code"):
        assert policies.CALLSTATE[k] == AGENTS
    for k in ("POST /calls/{call_id}/caller/chat/verify/start", "POST /calls/{call_id}/caller/chat/verify/code", "GET /calls/{call_id}/caller/demo-phone", "POST /calls/{call_id}/chat/voice"):
        assert policies.CALLSTATE[k] == frozenset({"browser"})


def test_the_worker_has_one_identity_for_every_agent():
    """No per-agent certificate: `agent` is the worker's only identity; call-state checks which agent it acts as."""
    assert AGENTS == {"agent"}
    assert not [n for n in IDENTITIES if n.startswith("agent-")]
    for name in (*WIDENED, "STT"):
        assert not any(n.startswith("agent-") for who in getattr(policies, name).values() for n in who), name
