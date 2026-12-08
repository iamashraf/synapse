"""The LangGraph demo's flow (e2e/demo/graph-demo-flow.json, posted as a draft by e2e/demo/graph-flow-host.spec.mjs) must pass
the validator with the call resolver, the edge walk, and the compile check, so a take never fails on its own document."""
import json
from pathlib import Path

from synapse.flow import simulate, store
from synapse.flow.catalogue import DEFAULT
from synapse.flow.graphview import from_graph_view, graph_view
from synapse.flow.model import graph_only
from synapse.flow.validate import validate
from synapse.workers.flow_graph import compile_check
from seeded import CATALOGUE

DOC = from_graph_view(json.loads((Path(__file__).parents[1] / "e2e/demo/graph-demo-flow.json").read_text()))


def test_demo_flow_validates_with_call_targets():
    assert graph_only(DOC)
    assert validate(DOC, CATALOGUE, flows=store.active_docs(store.FLOWS_ROOT)).issues == ()


def test_demo_flow_walk_covers_every_edge():
    walked = simulate.walk(DOC, DEFAULT)
    assert walked.issues == [] and walked.edges == walked.edges_covered


def test_demo_flow_compiles_and_draws_routes_and_handoff():
    result = compile_check(DOC)
    assert result.errors == []
    assert all(s in result.picture for s in ("declines=2", "to_general", "order_review", "order_confirm"))


def test_demo_flow_round_trips_through_the_graph_view():
    assert from_graph_view(graph_view(DOC)) == DOC
