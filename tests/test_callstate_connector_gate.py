"""Call-state allows a connector tool call only on a flow step that lists the tool: no flow, or another step, is refused
before the per-call cap is spent, and the worker audits the refusal under its own reason."""
import asyncio

from session_harness import lost_card_harness
from test_connector_tools import active_crm, audit_rows, connector_flows
from synapse.workers import connector_tools

TOOL = "lookup_crm"
REQ = "0" * 32  # one id for every gate here: grants with the same id are used up in order


def gate(h):
    return h.runner.run(h._real_client.connector_call(TOOL, "strong_verified", REQ))


def call(h):
    return h.app.state.calls[h.call_id]


def refusals(h):
    return [r for r in h.audit() if r["action"] == "tool.connector_call" and r["outcome"] == "refused"]


def grant(h, connectors):
    """What the active agent's pinned definition lists (no seed lists a connector)."""
    call(h)["flow"]["studio"]["agents"][call(h)["record"].active]["definition"]["connectors"] = connectors


def on_flow(tmp_path, monkeypatch):
    active_crm(tmp_path / "a", monkeypatch)  # registered and active: only the flow gate is left to refuse
    h = lost_card_harness(tmp_path / "h", flows_root=connector_flows(tmp_path))
    grant(h, [TOOL])
    return h


def test_a_call_with_no_flow_is_refused_and_the_cap_is_not_spent(tmp_path, monkeypatch):
    h = on_flow(tmp_path, monkeypatch)
    call(h)["flow"] = None  # what call-state does with a flow part that fails verification
    assert gate(h) == {"refused": "no flow", "code": "tool_no_flow"}
    assert refusals(h)[-1]["reason"] == "no flow" and call(h).get("connector_calls", 0) == 0


def test_a_step_that_does_not_list_the_tool_is_refused(tmp_path, monkeypatch):
    active_crm(tmp_path / "a", monkeypatch)
    h = lost_card_harness(tmp_path / "h")  # main_line v001: no step lists lookup_crm
    assert gate(h) == {"refused": "not in step", "code": "tool_not_in_step"}
    assert refusals(h)[-1]["reason"] == "not in step" and call(h).get("connector_calls", 0) == 0


def test_a_confirm_step_is_refused(tmp_path, monkeypatch):
    h = on_flow(tmp_path, monkeypatch)
    call(h)["flow"]["pos"]["step"] = "freeze_confirm"  # not an agent step: no model tools there
    assert gate(h) == {"refused": "not in step", "code": "tool_not_in_step"}


def test_a_step_that_lists_the_tool_is_allowed_and_counted(tmp_path, monkeypatch):
    h = on_flow(tmp_path, monkeypatch)
    assert gate(h) == {"ok": True, "customer": "C1001"} and call(h)["connector_calls"] == 1


def test_the_worker_audits_each_refusal_under_its_own_reason(tmp_path, monkeypatch):
    h = on_flow(tmp_path, monkeypatch)
    rt = connector_tools.from_env(client=h._real_client)
    call(h)["flow"]["pos"]["step"] = "freeze_confirm"
    assert h.runner.run(rt.call(TOOL, h.call_id, {})) == f"Refused: {connector_tools.REFUSED['tool_not_in_step']}. Do not retry; explain to the caller."
    call(h)["flow"] = None
    assert h.runner.run(rt.call(TOOL, h.call_id, {})) == f"Refused: {connector_tools.REFUSED['tool_no_flow']}. Do not retry; explain to the caller."
    assert [r["reason"] for r in audit_rows(tmp_path / "a")[-2:]] == ["tool_not_in_step", "tool_no_flow"] and not [r for r in audit_rows(tmp_path / "a") if r["reason"] == "tool_ok"]


def test_on_the_flow_engine_a_listed_tool_is_offered_allowed_and_fetched(tmp_path, monkeypatch):
    # the whole path: the step guard passes the listed tool, the agent offers it, call-state checks its own position, the CRM is hit
    # the entry agent's definition lists the connector too (no seed does)
    monkeypatch.setattr("synapse.workers.defined_agent.DefinedAgent.connector_grants", lambda self: ("lookup_crm",))
    from fake_llm import call as asks, say
    from session_harness import harness
    from test_connector_tools import BODY
    from synapse.guard import mask_display
    from synapse.workers.common import safe_tool_result
    w = active_crm(tmp_path / "a", monkeypatch)
    result = safe_tool_result(mask_display(BODY))
    h = harness(tmp_path / "h", engine=True, verified=True, flows_root=connector_flows(tmp_path),
                responses=[asks("who", TOOL), say(result, "gold")])
    grant(h, [TOOL])
    h.run("who")
    assert TOOL in h.fake.tools[0] and h.tool_outputs() == [result] and w.hits == ["/customers/C1001"]
    assert audit_rows(tmp_path / "a")[-1]["reason"] == "tool_ok"


def test_an_overdue_step_is_expired_before_the_tool_is_checked(tmp_path, monkeypatch):
    # front lists the tool, but its time is up: the clock moves the call on (to the end step) before the gate reads the step
    h = on_flow(tmp_path, monkeypatch)
    call(h)["flow"]["pos"]["deadline_at"] = 0
    assert gate(h) == {"refused": "not in step", "code": "tool_not_in_step"} and call(h).get("connector_calls", 0) == 0


def test_a_damaged_position_is_refused_not_an_error(tmp_path, monkeypatch):
    h = on_flow(tmp_path, monkeypatch)
    call(h)["flow"]["pos"]["step"] = "no_such_step"
    assert gate(h) == {"refused": "not in step", "code": "tool_not_in_step"} and call(h).get("connector_calls", 0) == 0


def test_the_worker_maps_only_exact_refusals(tmp_path, monkeypatch):
    # a refusal that merely contains "step", "flow", "cap" or "tier" is tool_denied
    active_crm(tmp_path / "a", monkeypatch)
    seen = {}

    class Gate:
        async def connector_call(self, tool, need, req):
            return {"refused": seen["why"]}
    rt = connector_tools.from_env(client=Gate())
    cases = {"call cap reached": "tool_cap", "tier too low": "tool_tier", "tier too low: needs strong_verified": "tool_tier",
             "not in step": "tool_not_in_step", "no flow": "tool_no_flow", "not the current step": "tool_denied",
             "stored flow failed verification": "tool_denied", "escalation unstaffed": "tool_denied", "gate unavailable": "tool_denied"}
    for why, reason in cases.items():
        seen["why"] = why
        asyncio.run(rt.call(TOOL, "c1", {}))
        assert audit_rows(tmp_path / "a")[-1]["reason"] == reason, why


def test_the_worker_reads_the_code_not_the_words(tmp_path, monkeypatch):
    active_crm(tmp_path / "a", monkeypatch)
    seen = {}

    class Gate:
        async def connector_call(self, tool, need, req):
            return {"refused": "reworded by call-state", **seen}
    rt = connector_tools.from_env(client=Gate())
    for code, reason in {"tool_cap": "tool_cap", "tool_tier": "tool_tier", "tool_breaker_open": "tool_breaker_open", "made_up": "tool_denied"}.items():
        seen["code"] = code
        asyncio.run(rt.call(TOOL, "c1", {}))
        assert audit_rows(tmp_path / "a")[-1]["reason"] == reason, code


def test_a_studio_agent_gets_no_connector_tool_even_on_a_step_that_lists_it(tmp_path, monkeypatch):
    # the design needs both the step and the agent to grant it; studio agents have no connector grant yet, so none
    from livekit.agents.llm import function_tool
    from test_connector_tools import _lost_step
    from synapse.workers import defined_agent as da

    async def run(raw_arguments: dict) -> str:
        return ""
    fake = function_tool(run, raw_schema={"name": TOOL, "description": "x", "parameters": {"type": "object", "properties": {}}})
    monkeypatch.setattr(connector_tools, "offered", lambda rt, call_id: [fake])

    agent = da.DefinedAgent(da.Pinned("studio_x", "x", ("list_cards",), (), "x", "strong_verified"), step=_lost_step(TOOL))
    asyncio.run(agent._offer_connector_tools("c1"))
    assert TOOL not in {t.id for t in agent.tools}


def test_the_offer_reads_the_export_off_the_event_loop(monkeypatch):
    from test_connector_tools import _lost_step
    from synapse.workers import defined_agent as da
    seen = []

    def spy(rt, call_id):  # the export read and a stale-export audit fsync happen in here
        try:
            asyncio.get_running_loop()
            seen.append("loop")
        except RuntimeError:
            seen.append("thread")
        return []
    monkeypatch.setattr(connector_tools, "offered", spy)
    agent = da.DefinedAgent(da.Pinned("studio_x", "x", ("list_cards",), (), "x", "strong_verified"), step=_lost_step(TOOL))
    agent.connector_grants = lambda: None
    asyncio.run(agent._offer_connector_tools("c1"))
    assert seen == ["thread"]


def test_a_gate_whose_change_does_not_commit_frees_its_grant_and_probe_slot(tmp_path, monkeypatch):
    """review-merged item 4: the breaker's grant (and a half-open probe slot) is taken inside mutate; a commit that fails
    answers 503, the worker never reports, so the slot must be freed at once, not after open_for."""
    import sqlite3
    import psycopg
    h = on_flow(tmp_path, monkeypatch)
    br, key = h.app.state.breaker, "connector:crm"
    from synapse.callstate.breaker import _Key
    br._keys[key] = _Key(opened_at=br.clock() - br.open_for - 1)  # half open: the next gate is the probe
    real = h.app.state.store.save_call

    def failing(*a, **k):
        raise sqlite3.OperationalError("disk gone") if h.app.state.store.backend == "sqlite" else psycopg.OperationalError("gone")
    monkeypatch.setattr(h.app.state.store, "save_call", failing)
    import httpx
    import pytest
    with pytest.raises(httpx.HTTPStatusError, match="503"):
        gate(h)
    assert br._keys[key].probe is None and not br._grants
    monkeypatch.setattr(h.app.state.store, "save_call", real)
    assert gate(h) == {"ok": True, "customer": "C1001"} and br._keys[key].probe is not None  # the slot was free for the next gate


def test_a_listed_tool_the_active_definition_does_not_grant_is_refused_and_not_counted(tmp_path, monkeypatch):
    h = on_flow(tmp_path, monkeypatch)
    grant(h, [])  # the step lists it, the pinned definition does not
    assert gate(h) == {"refused": "not granted"}
    assert refusals(h)[-1]["reason"] == "not granted" and call(h).get("connector_calls", 0) == 0
