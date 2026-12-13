"""compile_check: a flow document becomes a typed LangGraph StateGraph (system keys plus author keys with reducers),
`when` becomes conditional edges, `set` becomes the node's delta, and node writes are checked because LangGraph does not
check them. compile_check builds and draws the graph; it never runs a node. The run tests below drive the built graph
only to prove what the compiled shape does."""
import asyncio
import json
import operator
import typing
from pathlib import Path

import pytest

pytest.importorskip("langgraph")

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command

from synapse.flow import loader
from synapse.flow.model import SYSTEM_KEYS
from synapse.workers import flow_graph
from synapse.workers.flow_graph import (WriteRefused, build, compile_check, compile_flow, initial_state, mermaid,
                                        state_schema, structure_digest)
from test_flowdoc_v2 import doc, with_call

ROOT = Path(__file__).resolve().parents[1]


def test_v1_doc_compiles_as_before_and_draws_the_same_picture():
    d, _ = loader.load_file(ROOT / "flows/lost_card_line/v002.yaml")
    found = compile_check(d)
    assert found.errors == []
    assert found.picture == mermaid(compile_flow(d, sync=True, hosted=True))  # the shape call-state runs
    assert set(compile_flow(d).channels) - {"__start__"} >= {"step", "event", "seq"}
    assert not any(k.startswith("v__") for k in compile_flow(d).channels)


def test_v2_state_schema_has_system_keys_and_author_keys_with_reducers():
    schema = state_schema(doc())
    hints = typing.get_type_hints(schema, include_extras=True)
    assert SYSTEM_KEYS <= set(hints)
    assert {k for k in hints if k.startswith("v__")} == {"v__card_kind", "v__asked_twice", "v__tries", "v__note"}
    assert typing.get_args(hints["v__card_kind"]) == ("debit", "credit")
    assert typing.get_args(hints["v__tries"])[1] is flow_graph.capped_add
    assert typing.get_args(hints["v__asked_twice"])[1] is operator.or_
    channels = {k: type(v).__name__ for k, v in compile_flow(doc()).compile().channels.items()}
    assert channels["v__tries"] == channels["v__asked_twice"] == "BinaryOperatorAggregate"
    assert channels["v__note"] == channels["tier"] == "LastValue"


def test_v2_compile_check_returns_no_errors_and_a_picture_with_routes():
    found = compile_check(doc(with_call()))
    assert found.errors == []
    assert '"timeout if asked_twice"' in found.picture or "timeout if asked_twice" in found.picture
    assert "max_turns if card_kind=credit" in found.picture and "human__enter" in found.picture
    assert "handover__enter" in found.picture and "handoff" in found.picture


def test_compile_check_never_runs_a_node(monkeypatch):
    async def boom(step_id, state):
        raise AssertionError("compile_check ran a node")
    monkeypatch.setattr(flow_graph, "_no_effects", boom)
    assert compile_check(doc(with_call())).errors == []


def test_compile_check_reports_a_graph_that_cannot_be_built():
    d = doc(lambda x: x["steps"]["lost_card"]["when"]["timeout"][0].update(to="ghost"))
    found = compile_check(d)
    assert [e.code for e in found.errors] == ["compile_failed"] and found.picture == ""
    assert "ghost" in found.errors[0].message


def test_compile_check_compiles_the_hosted_shape_call_state_runs(monkeypatch):
    real = flow_graph.hosted_waiting
    def broken(step):
        raise RuntimeError("hosted shape only")
    monkeypatch.setattr(flow_graph, "hosted_waiting", broken)
    d, _ = loader.load_file(ROOT / "flows/lost_card_line/v002.yaml")  # a v1 flow: checked too
    found = compile_check(d)
    assert [e.code for e in found.errors] == ["compile_failed"] and "hosted shape only" in found.errors[0].message
    assert found.picture == ""
    monkeypatch.setattr(flow_graph, "hosted_waiting", real)
    assert "__wait" in compile_check(d).picture


@pytest.mark.parametrize("path", sorted(ROOT.glob("flows/*/v*.yaml")), ids=lambda p: f"{p.parent.name}/{p.name}")
def test_every_repo_flow_passes_compile_check(path):
    d, _ = loader.load_file(path)
    assert compile_check(d).errors == []


def test_structure_digest_of_a_v2_doc_tracks_its_routes():
    base = structure_digest(doc())
    assert structure_digest(doc(lambda x: x["steps"]["lost_card"]["when"].pop("timeout"))) != base



def drive(d, events, effects=None):
    async def go():
        graph = build(d, effects)
        cfg = {"configurable": {"thread_id": "t"}}
        out = await graph.ainvoke(initial_state(d), cfg)
        for e in events:
            assert "__interrupt__" in out, out
            out = await graph.ainvoke(Command(resume=e), cfg)
        return out
    return asyncio.run(go())


def test_initial_state_takes_the_declared_defaults():
    assert initial_state(doc()) == {"step": "front", "event": None, "seq": 0, "v__card_kind": "debit",
                                    "v__asked_twice": False, "v__tries": 0, "v__note": "none_yet"}


def test_set_writes_and_when_routes_on_the_written_value():
    out = drive(doc(), ["handoff_lost_card", "confirm_request_freeze", "no", "timeout"])
    assert out["step"] == "human" and "__interrupt__" not in out
    assert out["v__asked_twice"] is True and out["v__tries"] == 1 and out["v__note"] == "front_done"


def test_reducers_apply_and_the_first_matching_route_wins():
    out = drive(doc(), ["handoff_lost_card", "confirm_request_freeze", "yes", "max_turns"])
    assert out["step"] == "human" and out["v__card_kind"] == "credit"
    out = drive(doc(lambda x: x["steps"]["lost_card"]["when"].update(max_turns=[{"key": "tries", "eq": 2, "to": "human"}])),
                ["handoff_lost_card", "handoff_front_door", "handoff_lost_card", "max_turns"])
    assert out["v__tries"] == 2 and out["step"] == "human"


def test_no_route_matches_so_the_on_target_is_taken():
    out = drive(doc(), ["handoff_lost_card", "timeout"])
    assert out["step"] == "bye" and out["v__asked_twice"] is False


def test_call_step_ends_on_handoff_and_routes_error():
    async def effects(step_id, state):
        return "handoff" if step_id == "handover" else None
    out = drive(doc(with_call()), ["handoff_lost_card", "timeout"], effects)
    assert out["step"] == "handover" and "__interrupt__" not in out

    async def failing(step_id, state):
        return "error" if step_id == "handover" else None
    assert drive(doc(with_call()), ["handoff_lost_card", "timeout"], failing)["step"] == "human"



def _one_node_graph(schema, node):
    g = StateGraph(schema)
    g.add_node("n", node)
    g.add_edge(START, "n")
    g.add_edge("n", END)
    return g.compile()


@pytest.mark.parametrize("bad", [{"v__nope": 1}, {"v__tries": "two"}, {"v__card_kind": "platinum"}, {"v__tries": True},
                                 {"tier": "card_verified"}, {"ended": True}, {"junk": 1}])
def test_write_check_refuses_inside_a_running_graph(bad):
    d = doc()
    schema, start = state_schema(d), initial_state(d)
    loose = _one_node_graph(schema, lambda state: bad)
    assert "platinum" not in json.dumps(bad) or loose.invoke(start)["v__card_kind"] == "platinum"
    checked = _one_node_graph(schema, flow_graph.checked_writes(d, lambda state: bad))
    with pytest.raises(WriteRefused) as e:
        checked.invoke(start)
    assert next(iter(bad)) in str(e.value)


def test_write_check_passes_good_writes():
    d = doc()
    node = flow_graph.checked_writes(d, lambda state: {"step": "front", "seq": 1, "event": None, "v__tries": 1})
    assert _one_node_graph(state_schema(d), node).invoke(initial_state(d))["v__tries"] == 1


def test_add_saturates_at_the_int_cap_both_ways():
    cap = flow_graph.INT_CAP
    assert flow_graph.capped_add(cap - 1, 5) == cap and flow_graph.capped_add(-cap, -1) == -cap
    assert flow_graph.capped_add(1, 5) == 6


@pytest.mark.parametrize("value", [flow_graph.INT_CAP + 1, -flow_graph.INT_CAP - 1])
def test_write_check_refuses_an_int_past_the_cap(value):
    d = doc()
    node = flow_graph.checked_writes(d, lambda state: {"v__tries": value})
    with pytest.raises(WriteRefused):
        _one_node_graph(state_schema(d), node).invoke(initial_state(d))


def test_a_counter_in_a_loop_stops_at_the_cap():
    d = doc()
    start = {**initial_state(d), "v__tries": flow_graph.INT_CAP - 1}
    node = flow_graph.checked_writes(d, lambda state: {"v__tries": 1})
    out = _one_node_graph(state_schema(d), node).invoke(start)
    assert out["v__tries"] == flow_graph.INT_CAP
    out = _one_node_graph(state_schema(d), node).invoke(out)
    assert out["v__tries"] == flow_graph.INT_CAP


def test_sync_effects_compile_sync_nodes_that_run_with_the_sync_api():
    seen = []

    def effects(step_id, state):
        seen.append(step_id)
        return None
    d = doc()
    graph = compile_flow(d, effects, sync=True).compile(checkpointer=InMemorySaver())
    cfg = {"configurable": {"thread_id": "t"}}
    out = graph.invoke(initial_state(d), cfg)
    out = graph.invoke(Command(resume="handoff_lost_card"), cfg)
    assert out["step"] == "lost_card" and out["v__tries"] == 1 and seen == ["front", "lost_card"]
    assert sorted(compile_flow(d, effects, sync=True).nodes) == sorted(compile_flow(d).nodes)
