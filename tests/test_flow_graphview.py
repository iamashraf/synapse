import copy
import json

import pytest

from flow_fixtures import mutate
from synapse.flow.graphview import from_graph_view, graph_view
from synapse.flow.loader import FlowFormatError, sha256


def test_graph_view_nodes_and_edges_match_example():
    view = graph_view(mutate())
    assert [n["id"] for n in view["nodes"]] == ["front", "lost_card", "freeze_confirm", "bye"]
    front = view["nodes"][0]
    assert (front["type"], front["agent"], front["tools"]) == ("agent", "front_door", ["check_verification"])
    assert {"from": "freeze_confirm", "event": "yes", "to": "lost_card"} in view["edges"]
    assert {"from": "front", "event": "handoff_lost_card", "to": "lost_card"} in view["edges"]
    assert "on" not in front and view["start"] == "front"


def test_graph_view_edge_count_equals_on_entries():
    doc = mutate()
    assert len(graph_view(doc)["edges"]) == sum(len(s.on) for s in doc.steps.values()) == 12


def test_graph_view_is_json_serialisable():
    view = graph_view(mutate())
    assert json.loads(json.dumps(view)) == view


def test_graph_view_round_trip():
    doc = mutate()
    assert sha256(from_graph_view(graph_view(doc))) == sha256(doc)
    assert sha256(from_graph_view(json.loads(json.dumps(graph_view(doc))))) == sha256(doc)


def test_graph_view_round_trip_with_collect():
    def f(d):
        d["steps"]["menu"] = {"type": "collect", "slot": "choice", "prompt_line": "GREETING", "tries": 2,
                              "timeout_s": 30, "options": {"card": ["lost card", "stolen"], "other": ["something else"]},
                              "on": {"choice_card": "bye", "choice_other": "bye", "unclear": "bye", "timeout": "bye"}}
    doc = mutate(f)
    assert sha256(from_graph_view(graph_view(doc))) == sha256(doc)


def test_graph_view_does_not_change_the_document():
    doc = mutate()
    before = doc.model_dump()
    view = graph_view(doc)
    view["nodes"][0]["tools"].append("x")
    assert doc.model_dump() == before


def test_from_graph_view_refuses_extra_fields():
    base = graph_view(mutate())
    cases = []
    for place in ("top", "node", "edge"):
        v = copy.deepcopy(base)
        {"top": v, "node": v["nodes"][0], "edge": v["edges"][0]}[place]["surprise"] = 1
        cases.append(v)
    for v in cases:
        with pytest.raises(FlowFormatError):
            from_graph_view(v)


def test_from_graph_view_goes_through_the_strict_model():
    v = graph_view(mutate())
    v["nodes"][0]["max_turns"] = 9999
    with pytest.raises(FlowFormatError, match="^schema"):
        from_graph_view(v)


def test_from_graph_view_refuses_malformed_views():
    base = graph_view(mutate())

    def broken(fn):
        v = copy.deepcopy(base)
        fn(v)
        with pytest.raises(FlowFormatError):
            from_graph_view(v)

    broken(lambda v: v["nodes"].append(dict(v["nodes"][0])))  # duplicate node id
    broken(lambda v: v["edges"].append(dict(v["edges"][0], to="bye")))  # second edge on one event
    broken(lambda v: v["edges"].append({"from": "ghost", "event": "x", "to": "bye"}))
    broken(lambda v: v["nodes"][0].update(on={"timeout": "bye"}))
    broken(lambda v: v.pop("start"))
    broken(lambda v: v["edges"].append({"from": "bye", "event": ["x"], "to": "bye"}))
    broken(lambda v: v.update(nodes="x"))
    broken(lambda v: v["nodes"][0].update(tools=object()))
    with pytest.raises(FlowFormatError):
        from_graph_view("not a dict")  # type: ignore[arg-type]


def test_body_of_round_trip_keeps_the_original_body():
    from flow_fixtures import example_data
    from synapse.flow.graphview import body_of
    data = example_data()
    del data["steps"]["freeze_confirm"]["timeout_s"]  # a default the author left out
    data["steps"]["lost_card"]["on"].pop("timeout")
    doc = mutate(lambda d: d.update(data))
    assert body_of(from_graph_view(graph_view(doc))) == data


def test_body_of_omits_unset_optionals_and_loads_back_equal():
    from synapse.flow.graphview import body_of
    doc = mutate()
    body = body_of(doc)
    assert "line" not in body["steps"]["bye"] and "on" not in body["steps"]["bye"]
    assert sha256(from_graph_view(graph_view(doc))) == sha256(doc)
