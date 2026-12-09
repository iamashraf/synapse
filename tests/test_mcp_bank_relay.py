"""MCP slice 6: the bank tools reach call-state through the MCP server. Call-state still decides and runs every bank action
(tier, card handles, read-back, single use, customer from the call); the server relays the worker's own token and agent
claim, checks the body's shape and records one tool event. The other built-in tools stay direct (MCP spec section 7)."""
import contextlib
import os
import uuid

import httpx
import pytest

from mcp_relay import enable
from session_harness import lost_card_harness
from synapse.callstate import pgconn
from synapse.policy import agent_identity
from synapse.studio import catalogue
from synapse.studio.blocks.tool import ToolDef, validate_tool
from tests.peer import Peer


@pytest.fixture
def relayed(tmp_path, monkeypatch):
    box = {}
    monkeypatch.setenv("STATE_DB", str(tmp_path / "relayed.db"))
    t = enable(monkeypatch, lambda: [box["h"].app])
    h = box["h"] = lost_card_harness(tmp_path)
    h.mcp = t
    h.events = lambda: [(r["reason"], r["tool_version"], r["tool_outcome"]) for r in h.audit() if r["action"] == "tool.event"]
    yield h
    h.close()


@contextlib.contextmanager
def own_bank_schema(monkeypatch):
    """A second call-state beside the fixture's: its own SQLite file (STATE_DB, set by the caller) or, on Postgres, its own
    schema (a second store on one schema takes the database over and closes the first)."""
    if os.environ.get("STORE_BACKEND") != "postgres":
        yield
        return
    schema = "t_" + uuid.uuid4().hex
    plain = {k: v for k, v in os.environ.items() if k != "CALLSTATE_PG_SCHEMA"}

    def admin(sql):
        conn = pgconn.connect(env=plain)
        try:
            conn.execute(sql)
        finally:
            conn.close()
    admin(f"CREATE SCHEMA {schema}")
    with monkeypatch.context() as m:
        m.setenv("CALLSTATE_PG_SCHEMA", schema)
        try:
            yield
        finally:
            admin(f"DROP SCHEMA {schema} CASCADE")


def test_only_the_moved_tools_are_relayed():
    assert catalogue.RELAYED == {"list_cards", "get_balance", "list_transactions", "request_freeze", "confirm_freeze", "freeze_card",
                                 "request_order_card", "confirm_order_card", "order_card", "request_dispute", "confirm_dispute", "open_dispute"}


FLOW = [("list_cards",), ("freeze_card", "card-1"), ("request_freeze", "card-1"), ("confirm_freeze", "card-1"), ("freeze_card", "card-1"),
        ("freeze_card", "card-1"), ("get_balance",), ("list_transactions",), ("open_dispute", "txn-1", "x"), ("request_dispute", "txn-1", "not mine"),
        ("confirm_dispute", "txn-1"), ("open_dispute", "txn-1"), ("request_order_card", "card-1")]


def answers(h):
    return [h.runner.run(getattr(h._real_client, f)(*a)) for f, *a in FLOW]


def test_every_bank_action_answers_through_the_server_as_it_does_direct(tmp_path, monkeypatch, relayed):
    monkeypatch.delenv("MCP_URL")  # this harness's client talks to call-state directly, on a bank of its own
    monkeypatch.setenv("STATE_DB", str(tmp_path / "direct.db"))
    with own_bank_schema(monkeypatch):
        direct = lost_card_harness(tmp_path / "direct")
        try:
            want = answers(direct)
        finally:
            direct.close()
    monkeypatch.setenv("MCP_URL", "http://mcp/mcp/")
    assert answers(relayed) == want
    assert any("refused" in a for a in want) and any("refused" not in a for a in want)
    events = relayed.events()
    assert [e[0] for e in events] == [f for f, *_ in FLOW] and {e[1] for e in events} == {"builtin"}
    assert [e[2] == "ok" for e in events] == ["refused" not in a for a in want]


def test_the_server_down_is_a_fault_the_tools_already_handle(relayed):
    relayed.mcp.fail = True
    with pytest.raises(httpx.TransportError):
        relayed.runner.run(relayed._real_client.get_balance())


def test_other_routes_stay_direct(relayed):
    relayed.mcp.fail = True
    assert relayed.runner.run(relayed._real_client.get_record())["tier"]


def test_the_server_checks_the_body_shape_before_call_state(relayed):
    runner = relayed.mcp.server(relayed.call_id)
    out = relayed.runner.run(runner.relay(relayed.call_id, "get_balance", {"body": {"card": "", "pan": "x"}, "flow": False}, {}))
    assert out == {"ok": False, "outcome": "bad_params"}
    out = relayed.runner.run(runner.relay(relayed.call_id, "get_balance", {"body": {"reason": "x" * 201}, "flow": False}, {}))
    assert out == {"ok": False, "outcome": "bad_params"}


def test_with_no_worker_token_call_state_refuses_the_relay(relayed):
    runner = relayed.mcp.server(relayed.call_id)
    out = relayed.runner.run(runner.relay(relayed.call_id, "get_balance", {"body": {}, "flow": False}, {}))
    assert out["ok"] and out["status"] == 403


def test_the_agent_claim_is_still_checked_when_the_server_relays():
    assert agent_identity.mismatch("mcp", "lost_card", "bank.get_balance", "front_door", None) == "front_door"
    assert agent_identity.mismatch("mcp", "front_door", "bank.get_balance", "front_door", None) is None
    assert agent_identity.mismatch("mcp", None, "bank.get_balance", "front_door", None) == "front_door"


def test_only_agents_and_the_server_reach_the_bank_routes():
    from synapse.tls import policies
    assert policies.CALLSTATE["POST /calls/{call_id}/action/freeze_card"] == frozenset({"agent", "mcp"})
    assert policies.CALLSTATE["POST /calls/{call_id}/action/tool_write"] == frozenset({"agent"})
    assert policies.CALLSTATE["POST /calls/{call_id}/handoff"] == frozenset({"agent"})


@pytest.mark.parametrize("name", ["freeze_card", "confirm_dispute", "get_balance"])
def test_a_new_tool_may_not_take_a_relayed_action_name(name):
    td = ToolDef.model_validate({"name": name, "impl": name, "backend": "http", "title": "x", "config": {"min_tier": "voice_verified", "max_calls": 2},
                                 "http": {"app": "crm", "method": "GET", "path": "/customers/{customer_id}/profile", "result": [{"name": "name", "type": "string"}]}})
    assert "name_is_other_impl" in [i.code for i in validate_tool(td)]


PIN = ("action", "outcome", "agent", "acting_agent", "prompt_id", "prompt_version", "prompt_sha256", "flow_version")


def test_a_relayed_bank_action_names_the_acting_agent_as_a_direct_run_does_and_records_the_relay(tmp_path, monkeypatch, relayed):
    monkeypatch.delenv("MCP_URL")
    monkeypatch.setenv("STATE_DB", str(tmp_path / "direct.db"))
    with own_bank_schema(monkeypatch):
        direct = lost_card_harness(tmp_path / "direct")
        direct._real_client._http._transport = httpx.ASGITransport(Peer(direct.app, "agent"))  # the worker's certificate, as in the stack
        try:
            answers(direct)
            want = [r for r in direct.audit() if "agent" in r]
        finally:
            direct.close()
    monkeypatch.setenv("MCP_URL", "http://mcp/mcp/")
    answers(relayed)
    got = [r for r in relayed.audit() if "agent" in r]
    bank = [r for r in got if r["action"] in catalogue.RELAYED]
    assert bank and all(r["agent"] == "agent" and r["acting_agent"] and r.get("prompt_version") for r in bank)
    assert [tuple(r.get(k) for k in PIN) for r in got] == [tuple(r.get(k) for k in PIN) for r in want]
    assert {r.get("via") for r in bank} == {"mcp"} and not any("via" in r for r in want)
