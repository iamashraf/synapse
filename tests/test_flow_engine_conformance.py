"""The LangGraph compiler agrees with the position machine (graph part)."""
import asyncio
import dataclasses
from pathlib import Path

import pytest
from langgraph.types import Command

from flow_fixtures import mutate
from synapse.flow import machine, simulate, store
from synapse.flow.validate import EVENTS_BY_TYPE
from synapse.workers.flow_graph import build, graph_target, is_waiting
from test_flow_simulate import small_flow

FLOWS = Path(__file__).resolve().parents[1] / "flows"
DOCS = {"committed": lambda: store.read("lost_card_line", "v001", FLOWS), "example": mutate, "small": small_flow}


@pytest.mark.parametrize("name", DOCS)
def test_graph_edges_equal_machine_apply(name):
    doc = DOCS[name]()
    for sid, step in doc.steps.items():
        pos = dataclasses.replace(machine.start(doc, 0.0), step=sid, deadline_at=100.0)
        events = EVENTS_BY_TYPE[step.type] | step.on.keys() | {"bogus_event"}
        for event in events:
            try:
                expected = machine.apply(doc, pos, event, 1000.0).step  # past the deadline: timeout is due
            except machine.Refused:
                expected = None
            assert graph_target(doc, sid, event) == expected, (sid, event)


def test_graph_step_sequence_equals_machine_for_every_path_of_small_fixture_flows():
    for doc in (small_flow(), mutate()):
        for path in simulate.all_paths(doc):
            events = [next(e for e, t in doc.steps[a].on.items() if t == b) for a, b in zip(path, path[1:])]
            assert asyncio.run(_drive(doc, events)) == list(path)


async def _drive(doc, events):
    visited, todo = [], iter(events)

    async def effects(step_id, state):
        visited.append(step_id)
        return None if is_waiting(doc.steps[step_id]) or not doc.steps[step_id].on else next(todo)

    graph, cfg = build(doc, effects), {"configurable": {"thread_id": "t"}}
    out = await graph.ainvoke({"step": doc.start, "event": None, "seq": 0}, cfg)
    while "__interrupt__" in out:
        out = await graph.ainvoke(Command(resume=next(todo)), cfg)
    return visited

