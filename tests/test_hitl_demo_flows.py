"""The two people-in-the-loop demo flows. A: reviewed_order_line (a replacement order waits for a person's review).
B: the upset-caller line runs main_line, whose active version has the person edge. Both are the committed registry."""
from pathlib import Path

import pytest

from seeded import CATALOGUE
from synapse.flow import lines, machine, simulate, store
from synapse.flow.validate import validate

FLOWS = Path("flows")


def step(d, pos, *events):
    for t, event in enumerate(events, 1):
        pos = machine.apply(d, pos, event, t * 10_000.0)
    return pos.step


@pytest.fixture(scope="module")
def reviewed():
    return store.active_docs(FLOWS)("reviewed_order_line")


def test_flow_a_is_valid_and_every_edge_is_walked(reviewed):
    assert validate(reviewed, CATALOGUE).issues == ()
    walk = simulate.walk(reviewed, CATALOGUE)
    assert not walk.issues and walk.edges == walk.edges_covered


def test_flow_a_waits_for_a_person_then_asks_the_caller(reviewed):
    d, start = reviewed, machine.start(reviewed, 0.0)
    assert step(d, start, "handoff_lost_card", "confirm_order_replacement_card") == "order_review"
    assert step(d, start, "handoff_lost_card", "confirm_order_replacement_card", "approved") == "order_confirm"
    assert step(d, start, "handoff_lost_card", "confirm_order_replacement_card", "edited") == "order_confirm"


@pytest.mark.parametrize("decision", ["rejected", "timeout"])
def test_flow_a_reject_or_timeout_ends_with_a_person_on_the_caller_say_so(reviewed, decision):
    d, start = reviewed, machine.start(reviewed, 0.0)
    declined = step(d, start, "handoff_lost_card", "confirm_order_replacement_card", decision)
    assert d.steps[declined].type == "agent" and d.steps[declined].goal
    assert d.steps[step(d, start, "handoff_lost_card", "confirm_order_replacement_card", decision, "handoff_human")].type == "escalate"


def test_flow_b_the_upset_caller_line_runs_the_active_main_flow_with_the_person_edge():
    line = lines.resolve_line("upset_caller", root=FLOWS)
    main = lines.resolve_line("main", root=FLOWS)
    assert (line.flow, line.version) == (main.flow, main.version) == ("main_line", "v005")
    d = line.doc
    agents = {k: s for k, s in d.steps.items() if s.type == "agent"}
    assert agents and all(d.steps[s.on["handoff_human"]].type == "escalate" for s in agents.values())
