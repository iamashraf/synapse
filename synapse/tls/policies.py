"""Which identity may call which route. Keys are "<METHOD> <route path>" or "MOUNT <path>". Standard library only.

`browser` is the principal of the browser-facing listener, which has no client certificate. "*" is any CA-issued identity.
"""


def _table(rows: dict[str, set[str]]) -> dict[str, frozenset[str]]:
    return {key: frozenset(who) for key, who in rows.items()}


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
    "POST /calls/{call_id}/action/list_cards": {"agent"},
    "POST /calls/{call_id}/action/request_freeze": {"agent"},
    "POST /calls/{call_id}/action/confirm_freeze": {"agent"},
    "POST /calls/{call_id}/action/freeze_card": {"agent"},
    "POST /calls/{call_id}/voice/verify": {"agent"},
    "POST /calls/{call_id}/dob": {"agent"},
    "POST /calls/{call_id}/reset_verification": {"agent"},
    "DELETE /calls/{call_id}/voiceprint": {"agent"},
    "POST /calls/{call_id}/forget": {"agent"},
    "POST /admin/customers/{customer_id}/forget": {"retention"},
    "GET /healthz": {"*"},
})

MEMORY = _table({
    "GET /calls/{call_id}/memory": {"agent"},
    "POST /calls/{call_id}/memory": {"agent"},
    "DELETE /calls/{call_id}/memory": {"agent"},
    "DELETE /customers/{customer_id}/memory": {"callstate", "retention"},
    "GET /healthz": {"*"},
})

KNOWLEDGE = _table({
    "POST /search": {"agent"},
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
