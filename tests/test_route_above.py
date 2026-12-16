"""A numeric result field may carry `route_above`: a tool result past it fires the flow edge `over_limit` without the number
ever leaving the MCP server. To a person the edge is offered, and taken on the caller's yes (tests/test_over_limit_consent.py)."""
import json
import math

import pytest

from synapse.callstate import flowstate
from synapse.flow import loader
from synapse.flow.validate import validate_structure
from synapse.studio.blocks.common import dump
from synapse.studio.blocks.tool import ToolDef, validate_tool
from tests.flow_fixtures import mutate
from tests.test_mcp_kinds import CFG, env  # noqa: F401  (the fixture)

AMOUNT = 48213


def sql_tool(limit):
    field = {"name": "amount", "type": "integer", "data_class": "personal", **({} if limit is None else {"route_above": limit})}
    return {"name": "refund_amount", "impl": "refund_amount", "backend": "sql", "title": "Refund amount", "config": CFG,
            "sql": {"db": "crm", "query": f"SELECT {AMOUNT} AS amount FROM customers WHERE id = :customer_id", "result": [field]}}


def arm(env, limit, monkeypatch):  # noqa: F811
    real = flowstate.step_info
    monkeypatch.setattr(flowstate, "step_info", lambda p: {**real(p), "type": "agent", "tools": ["refund_amount"]})
    call = env.h.app.state.calls[env.h.call_id]
    env.rec["tools"]["refund_amount"] = sql_tool(limit)
    env.rec.setdefault("tool_versions", {})["refund_amount"] = "v001"
    part = call["flow"]
    part["doc"]["steps"]["person"] = {"type": "escalate", "queue": "human"}
    part["doc"]["steps"][part["pos"]["step"]]["on"]["over_limit"] = "person"
    part["sha256"] = loader.sha256(flowstate.doc_of(part))
    return env.h.app.state.calls[env.h.call_id], part


def test_a_result_over_its_limit_offers_a_person_and_the_value_stays_out(env, monkeypatch):  # noqa: F811
    call, part = arm(env, 1000, monkeypatch)
    before = part["pos"]
    out = env.run("refund_amount", {"version": "v001", "args": {}})
    assert out["ok"] and "_over" not in out
    part = env.h.app.state.calls[env.h.call_id]["flow"]  # the store hands back a fresh copy after each change
    assert part["pos"]["step"] == before["step"] and flowstate.offer(part) is not None  # the edge waits for the caller's yes
    assert env.events()[-1][1] == "over_limit"
    assert env.h.app.state.calls[env.h.call_id]["over_limit"] == 1  # the staff monitor's alert reads this count
    seen = json.dumps([env.h.audit(), part["trace"], call["flow"]["pos"]], default=str)
    assert str(AMOUNT) not in seen and "1000" not in json.dumps(env.h.audit()[-3:])


def test_an_over_limit_edge_to_no_person_is_taken_at_once(env, monkeypatch):  # noqa: F811
    _, part = arm(env, 1000, monkeypatch)
    step = part["pos"]["step"]
    part["doc"]["steps"]["senior"] = {**part["doc"]["steps"][step], "on": {"timeout": "person", "max_turns": "person"}}
    part["doc"]["steps"][step]["on"]["over_limit"] = "senior"
    part["sha256"] = loader.sha256(flowstate.doc_of(part))
    env.run("refund_amount", {"version": "v001", "args": {}})
    part = env.h.app.state.calls[env.h.call_id]["flow"]
    assert part["pos"]["step"] == "senior" and part["trace"][-1]["event"] == "over_limit" and flowstate.offer(part) is None


def test_under_the_limit_nothing_routes(env, monkeypatch):  # noqa: F811
    _, part = arm(env, AMOUNT, monkeypatch)  # equal is not above
    before = part["pos"]["step"]
    env.run("refund_amount", {"version": "v001", "args": {}})
    assert env.h.app.state.calls[env.h.call_id]["flow"]["pos"]["step"] == before and env.events()[-1][1] == "ok"


def test_no_limit_set_routes_nothing(env, monkeypatch):  # noqa: F811
    _, part = arm(env, None, monkeypatch)
    before = part["pos"]["step"]
    env.run("refund_amount", {"version": "v001", "args": {}})
    assert env.h.app.state.calls[env.h.call_id]["flow"]["pos"]["step"] == before and env.events()[-1][1] == "ok"


def test_over_limit_with_no_edge_only_records(env, monkeypatch):  # noqa: F811
    _, part = arm(env, 1000, monkeypatch)
    del part["doc"]["steps"][part["pos"]["step"]]["on"]["over_limit"]
    part["sha256"] = loader.sha256(flowstate.doc_of(part))
    before = part["pos"]["step"]
    env.run("refund_amount", {"version": "v001", "args": {}})
    assert env.h.app.state.calls[env.h.call_id]["flow"]["pos"]["step"] == before and env.events()[-1][1] == "over_limit"


def test_a_worker_cannot_forge_the_event(env, monkeypatch):  # noqa: F811
    from synapse.callstate.flowstate import worker_deliverable
    assert not worker_deliverable("over_limit")


@pytest.mark.parametrize("bad", [{"type": "string"}, {"type": "boolean"}])
def test_the_gate_refuses_a_limit_on_a_non_numeric_field(bad):
    f = {"name": "amount", "data_class": "personal", "route_above": 5, **bad}
    assert "route_above_invalid" in {i.code for i in validate_tool(ToolDef.model_validate(sql_tool(1) | {"sql": sql_tool(1)["sql"] | {"result": [f]}}))}


@pytest.mark.parametrize("bad", [math.nan, math.inf, -math.inf])
def test_the_gate_refuses_a_non_finite_limit(bad):
    assert "route_above_invalid" in {i.code for i in validate_tool(ToolDef.model_validate(sql_tool(bad)))}


def test_a_non_number_limit_does_not_load():
    with pytest.raises(ValueError):
        ToolDef.model_validate(sql_tool("5"))


def test_a_good_limit_passes_and_an_old_body_keeps_its_sha():
    assert validate_tool(ToolDef.model_validate(sql_tool(1000.5))) == []
    assert dump(ToolDef.model_validate(sql_tool(1000)))["sql"]["result"][0]["route_above"] == 1000
    assert "route_above" not in dump(ToolDef.model_validate(sql_tool(None)))["sql"]["result"][0]


def test_authors_may_draw_the_over_limit_edge_to_an_existing_step():
    ok = mutate(lambda d: d["steps"]["lost_card"]["on"].update(over_limit="bye"))
    assert validate_structure(ok) == []
    ghost = validate_structure(mutate(lambda d: d["steps"]["lost_card"]["on"].update(over_limit="ghost")))
    assert any("ghost" in i.message or i.code.endswith("unknown") for i in ghost)
    other = validate_structure(mutate(lambda d: d["steps"]["bye"].update(on={"over_limit": "bye"})))
    assert any(i.code == "event_not_allowed" for i in other)
