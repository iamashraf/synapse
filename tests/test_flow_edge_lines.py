"""Edge lines (Task 6b): a transition may name the fixed line spoken when that edge is taken."""
import json

import pytest

from flow_fixtures import mutate
from synapse.flow import loader, machine
from synapse.flow.catalogue import DEFAULT
from synapse.flow.graphview import from_graph_view, graph_view
from synapse.flow.loader import FlowFormatError
from synapse.flow.validate import validate
from synapse.workers import lines as worker_lines


def with_lines(**by_step):
    def f(d):
        for sid, lines in by_step.items():
            d["steps"][sid]["lines"] = lines
    return f


def codes(doc):
    return [(i.code, i.step) for i in validate(doc).issues]


def test_a_flow_without_edge_lines_keeps_its_hash():
    # the lines field is left out of the canonical form while empty, so every published hash stays valid
    assert b'"lines"' not in loader.canonical(mutate())


def test_edge_line_loads_and_changes_the_hash():
    doc = mutate(with_lines(freeze_confirm={"no": "FREEZE_NOT_CONFIRMED"}))
    assert doc.steps["freeze_confirm"].lines == {"no": "FREEZE_NOT_CONFIRMED"}
    assert loader.sha256(doc) != loader.sha256(mutate())


def test_edge_line_with_a_bad_id_is_refused_by_the_loader():
    with pytest.raises(Exception):
        mutate(with_lines(freeze_confirm={"no": "not a line"}))


def test_edge_line_for_an_event_the_step_does_not_have():
    assert ("edge_line_no_edge", "freeze_confirm") in codes(mutate(with_lines(freeze_confirm={"maybe": "GREETING"})))


def test_unknown_edge_line_id():
    assert ("unknown_line", "freeze_confirm") in codes(mutate(with_lines(freeze_confirm={"no": "NOPE"})))


def test_known_edge_line_is_valid():
    assert codes(mutate(with_lines(freeze_confirm={"no": "FREEZE_NOT_CONFIRMED", "failed": "FREEZE_FAILED"}))) == []


def test_built_line_only_on_its_own_kind_of_edge():
    ok = mutate(with_lines(front={"handoff_lost_card": "TRANSFER_LINE"}))
    assert codes(ok) == []
    bad = mutate(with_lines(freeze_confirm={"no": "TRANSFER_LINE"}))
    assert ("built_line_misplaced", "freeze_confirm") in codes(bad)
    assert ("built_line_misplaced", "lost_card") in codes(mutate(with_lines(lost_card={"timeout": "READBACK"})))


def test_built_line_cannot_be_a_step_line():
    d = mutate(lambda d: d["steps"]["front"].update(entry_line="TRANSFER_LINE"))
    assert ("unknown_line", "front") in codes(d)


def test_precedence_edge_line_wins_over_the_targets_entry_line():
    doc = mutate(with_lines(lost_card={"handoff_front_door": "BACK_AT_MENU"}))
    assert machine.entry_line(doc, "lost_card", "handoff_front_door") == "BACK_AT_MENU"  # not GREETING


def test_precedence_without_an_edge_line_the_targets_entry_line_applies():
    doc = mutate()
    assert machine.entry_line(doc, "lost_card", "handoff_front_door") == "GREETING"
    assert machine.entry_line(doc, "front", "handoff_lost_card") is None  # the target has no entry_line


def test_call_start_speaks_the_start_steps_entry_line():
    assert machine.start_line(mutate()) == "GREETING"


def test_graph_view_carries_edge_lines_and_round_trips():
    doc = mutate(with_lines(freeze_confirm={"no": "FREEZE_NOT_CONFIRMED"}, front={"handoff_lost_card": "TRANSFER_LINE"}))
    view = graph_view(doc)
    assert {"from": "freeze_confirm", "event": "no", "to": "lost_card", "line": "FREEZE_NOT_CONFIRMED"} in view["edges"]
    assert {"from": "freeze_confirm", "event": "yes", "to": "lost_card"} in view["edges"]  # no key when no line
    assert all("lines" not in n for n in view["nodes"])
    for v in (view, json.loads(json.dumps(view))):
        assert loader.sha256(from_graph_view(v)) == loader.sha256(doc)


def test_graph_view_refuses_lines_on_a_node_and_a_non_string_line():
    view = graph_view(mutate())
    view["nodes"][2]["lines"] = {"no": "GREETING"}
    with pytest.raises(FlowFormatError):
        from_graph_view(view)
    view = graph_view(mutate())
    view["edges"][0]["line"] = 5
    with pytest.raises(FlowFormatError):
        from_graph_view(view)


# ---- the catalogue against the code ----------------------------------------------------------------------------

def test_every_constant_line_id_is_a_string_constant_of_the_worker_lines():
    for line_id in DEFAULT.line_ids:
        assert isinstance(getattr(worker_lines, line_id, None), str), line_id


def test_every_built_line_names_a_builder_function_of_the_worker_lines():
    assert {b.id for b in DEFAULT.built} == {"TRANSFER_LINE", "READBACK", "FROZEN_LINE"}
    assert not {b.id for b in DEFAULT.built} & DEFAULT.line_ids
    for b in DEFAULT.built:
        assert callable(getattr(worker_lines, b.builder, None)), b.builder
