"""A service the call depends on is down: each tool says so in plain words, nothing leaks, nothing changes, and the
call goes on. Piece 8b appends its search_knowledge row to SERVICE_TOOLS when the knowledge tool exists."""
import httpx
import pytest
from fake_llm import call, say
from session_harness import Down, lost_card_harness

from synapse.workers import lines

# (agent, tool, arguments, the service that is down). Tools that need the session (transfer) are not in the table.
SERVICE_TOOLS = [
    ("lost_card", "list_cards", {}, "callstate"),
    ("lost_card", "request_freeze", {"card": "card-1"}, "callstate"),
    ("lost_card", "recall_memory", {"query": "card"}, "memory"),
]
PLAIN = ("cannot reach", "not available", "unavailable")


class DownMemory:
    call_id = "memory"

    def set_agent(self, label):
        pass

    async def recall(self, q):
        raise httpx.ConnectError("memory-secret-host:9")

    async def aclose(self):
        pass


def outage_harness(tmp_path, service, responses=()):
    h = lost_card_harness(tmp_path, responses=responses, **({"client": Down()} if service == "callstate" else {}))
    if service == "memory":
        h.deps.memory = DownMemory()
    return h


@pytest.mark.parametrize("agent,tool,args,service", SERVICE_TOOLS)
def test_service_tools_degrade(tmp_path, agent, tool, args, service):
    assert agent == "lost_card"
    h = outage_harness(tmp_path, service, [call("x", tool, **args)])
    if service == "callstate":  # the caller hears the fixed BANK_DOWN line, said by code (test_resilience_checks)
        h.run("x")
        assert [s.text for s in h.says][-1] == lines.BANK_DOWN
        h.run("hello again")
        assert h.session.current_agent is not None and len(h.llm.requests) >= 2  # the second turn reached the model
        return
    out = h.tool_output("x")
    assert isinstance(out, str) and "Traceback" not in out and "Error" not in out and "secret" not in out
    assert any(w in out.lower() for w in PLAIN)
    h.run("hello again")  # the call continues: another turn is taken
    assert h.session.current_agent is not None and len(h.llm.requests) >= 3


def test_nothing_is_frozen_when_callstate_is_down(tmp_path):
    h = outage_harness(tmp_path, "callstate", [call("x", "request_freeze", card="card-1")])
    h.run("x")
    assert not any(s.text.startswith("I'll freeze") for s in h.says)  # no read-back, so no yes to wait for
    rows = h.app.state.bank.execute("SELECT status FROM cards").fetchall()
    assert rows and {r[0] for r in rows} == {"active"}


def test_a_whole_turn_is_answered_when_memory_is_down(tmp_path):
    answer = "I can't see earlier calls right now, but I can help with today."
    h = outage_harness(tmp_path, "memory", [call("what did I say last time", "recall_memory", query="last time"),
                                            say("Earlier calls are not available right now.", answer)])
    h.run("what did I say last time")
    assert h.assistant_texts()[-1] == answer
