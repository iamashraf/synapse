"""Every route-policy table pinned whole. A track that adds a row updates this literal in the same commit: that is the point."""
from synapse.tls import policies

A, B, W = {"agent"}, {"browser"}, {"*"}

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
    "POST /calls/{call_id}/action/list_cards": A,
    "POST /calls/{call_id}/action/request_freeze": A,
    "POST /calls/{call_id}/action/confirm_freeze": A,
    "POST /calls/{call_id}/action/freeze_card": A,
    "GET /healthz": W,
    "POST /test/reset_bank": {"ops"},  # test posture only: policy_for drops it while the route is absent
}
MEMORY = {
    "GET /calls/{call_id}/memory": A,
    "POST /calls/{call_id}/memory": A,
    "DELETE /calls/{call_id}/memory": A,
    "GET /healthz": W,
}
KNOWLEDGE = {"POST /search": A, "GET /healthz": W}
TTS = {"POST /v1/audio/speech": A, "GET /v1/models": A, "GET /healthz": W}
STT = {"POST /v1/audio/transcriptions": A, "GET /v1/models": {"agent", "ops"}}


def test_every_policy_table_is_pinned_whole():
    tables = {k for k, v in vars(policies).items() if k.isupper() and isinstance(v, dict)}
    assert tables == {"CALLSTATE", "MEMORY", "KNOWLEDGE", "TTS", "STT"}  # a new table needs its pin here
    for name, pinned in (("CALLSTATE", CALLSTATE), ("MEMORY", MEMORY), ("KNOWLEDGE", KNOWLEDGE), ("TTS", TTS), ("STT", STT)):
        assert getattr(policies, name) == {k: frozenset(v) for k, v in pinned.items()}, name


# the three mutants the review found surviving, each as a named check
def test_record_does_not_allow_the_browser():
    assert "browser" not in policies.CALLSTATE["GET /calls/{call_id}/record"]


def test_request_freeze_does_not_allow_anyone():
    assert "*" not in policies.CALLSTATE["POST /calls/{call_id}/action/request_freeze"]


def test_memory_write_is_agent_only():
    assert policies.MEMORY["POST /calls/{call_id}/memory"] == frozenset({"agent"})
