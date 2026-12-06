"""Flow document schema 2: a typed `state:` block, `set:` and `when:` on steps, and the `call` step. Every v1 file keeps
its exact hash, structure digest, graph view and stored body (pinned by tests/fixtures/flowdoc_v1_baseline.json)."""
import copy
import json
from pathlib import Path

import pytest

from synapse.flow import loader
from synapse.flow.graphview import body_of, from_graph_view, graph_view
from synapse.flow.loader import FlowFormatError
from synapse.flow.model import SYSTEM_KEYS, graph_only
from synapse.flow.validate import validate, validate_calls, validate_structure

ROOT = Path(__file__).resolve().parents[1]
BASELINE = json.loads((ROOT / "tests/fixtures/flowdoc_v1_baseline.json").read_text())

V2 = """\
schema: 2
flow: card_kind_line
start: front
state:
  card_kind: {type: enum, values: [debit, credit], default: debit}
  asked_twice: {type: bool, default: false, reducer: latch}
  tries: {type: int, default: 0, reducer: add}
  note: {type: str, default: none_yet}
steps:
  front:
    type: agent
    agent: front_door
    entry_line: GREETING
    tools: [check_verification]
    max_turns: 200
    timeout_s: 1800
    on: {handoff_lost_card: lost_card, timeout: bye, max_turns: bye}
    set: {handoff_lost_card: {tries: 1, note: front_done}}
  lost_card:
    type: agent
    agent: lost_card
    tools: [list_cards, request_freeze, recall_memory]
    max_turns: 200
    timeout_s: 1800
    on: {handoff_front_door: front, confirm_request_freeze: freeze_confirm, timeout: bye, max_turns: bye}
    when:
      timeout: [{key: asked_twice, to: human}]
      max_turns: [{key: card_kind, eq: credit, to: human}, {key: tries, eq: 2, to: human}]
  freeze_confirm:
    type: confirm
    action: request_freeze
    on: {yes: lost_card, no: lost_card, unclear: lost_card, failed: lost_card, timeout: lost_card}
    set: {no: {asked_twice: true}, yes: {card_kind: credit}}
  human: {type: escalate, queue: general}
  bye: {type: end}
"""


def data() -> dict:
    return loader._parse(V2, "yaml")  # the strict parser: plain YAML would read `on` as True


def load(d: dict):
    return loader.load_text(json.dumps(d), fmt="json")


def doc(change=None):
    d = data()
    if change:
        change(d)
    return load(d)


def codes(issues):
    return sorted({i.code for i in issues})


# ---- v1 identity ---------------------------------------------------------------------------------------------------

def test_every_v1_flow_file_keeps_hash_view_and_body():
    files = sorted(ROOT.glob("flows/*/v*.yaml"))
    assert len(files) == len(BASELINE["flows"]) == 22
    for path in files:
        d, _ = loader.load_file(path)
        want = BASELINE["flows"][f"{path.parent.name}/{path.stem}"]
        assert loader.sha256(d) == want["sha256"], path
        assert json.dumps(graph_view(d), sort_keys=True) == json.dumps(want["graph_view"], sort_keys=True), path
        assert body_of(d) == want["body"], path
        assert not graph_only(d)
        assert validate_structure(d) == [], path
        assert from_graph_view(graph_view(d)) == d


def test_every_v1_flow_file_keeps_its_structure_digest():
    pytest.importorskip("langgraph")
    from synapse.workers.flow_graph import structure_digest
    for path in sorted(ROOT.glob("flows/*/v*.yaml")):
        d, _ = loader.load_file(path)
        assert structure_digest(d) == BASELINE["flows"][f"{path.parent.name}/{path.stem}"]["structure_digest"], path


def test_canonical_form_of_a_v1_doc_names_no_new_field():
    d, _ = loader.load_file(ROOT / "flows/main_line/v004.yaml")
    text = loader.canonical(d)
    for name in (b'"state"', b'"set"', b'"when"', b'"carry"'):
        assert name not in text


# ---- the model -----------------------------------------------------------------------------------------------------

def test_v2_doc_loads_at_the_deepest_form_and_is_graph_only():
    d = doc()
    assert d.schema_ == 2 and graph_only(d)
    assert d.state["card_kind"].values == ["debit", "credit"] and d.state["asked_twice"].reducer == "latch"
    assert d.steps["front"].set == {"handoff_lost_card": {"tries": 1, "note": "front_done"}}
    route = d.steps["lost_card"].when["max_turns"][1]
    assert (route.key, route.eq, route.to) == ("tries", 2, "human")
    assert d.steps["lost_card"].when["timeout"][0].eq is None
    assert validate_structure(d) == []
    assert validate(d).ok, validate(d).issues


def test_v2_doc_hash_covers_the_new_fields():
    base = loader.sha256(doc())
    assert loader.sha256(doc(lambda d: d["state"]["tries"].update(default=1))) != base
    assert loader.sha256(doc(lambda d: d["steps"]["freeze_confirm"]["set"]["no"].update(asked_twice=False))) != base
    assert loader.sha256(doc(lambda d: d["steps"]["lost_card"]["when"].pop("timeout"))) != base


@pytest.mark.parametrize("change", [
    lambda d: d["state"]["card_kind"].update(colour="red"),                       # unknown key in a state entry
    lambda d: d["state"]["card_kind"].update(type="text"),                        # type outside the closed list
    lambda d: d["state"]["tries"].update(reducer="max"),                          # reducer outside the closed list
    lambda d: d["state"].update({"Bad_Name": {"type": "bool", "default": False}}),  # name not lowercase snake
    lambda d: d["state"].update({"two__under": {"type": "bool", "default": False}}),
    lambda d: d["state"].update({f"k{i}": {"type": "bool", "default": False} for i in range(13)}),  # 17 keys
    lambda d: d["steps"]["lost_card"]["when"]["timeout"][0].update(unknown=1),
    lambda d: d["steps"]["front"].update(goto="x"),
    lambda d: d.update(schema=3),
    lambda d: d["state"]["note"].update(default="Free text, spoken"),            # str is an id, never text
])
def test_the_model_refuses(change):
    with pytest.raises(FlowFormatError):
        doc(change)


def test_set_literal_keeps_its_wire_type():
    # strict: a YAML true stays a bool and 1 stays an int; neither is coerced to the other
    d = doc()
    assert d.steps["freeze_confirm"].set["no"]["asked_twice"] is True
    assert type(d.steps["front"].set["handoff_lost_card"]["tries"]) is int


# ---- validator: one document ---------------------------------------------------------------------------------------

def issue(d, code):
    found = [i for i in validate_structure(d) if i.code == code]
    assert found, codes(validate_structure(d))
    return found[0]


def test_new_fields_need_schema_2():
    i = issue(doc(lambda d: d.update(schema=1)), "schema_2_required")
    assert i.path == "schema" and "schema: 2" in i.message


def test_state_key_may_not_be_a_system_key():
    for name in sorted(SYSTEM_KEYS):
        i = issue(doc(lambda d, n=name: d["state"].update({n: {"type": "bool", "default": False}})), "state_key_reserved")
        assert i.path == f"state.{name}"
    assert {"guard_locked", "guard_escalated", "tier", "verified", "ended", "ended_reason", "connector_calls", "fault",
            "faults", "phase", "step", "seq", "event"} == SYSTEM_KEYS


@pytest.mark.parametrize("entry, code", [
    ({"type": "bool", "default": 0}, "state_default_wrong"),
    ({"type": "int", "default": True}, "state_default_wrong"),       # a bool is not an int here
    ({"type": "int", "default": "three"}, "state_default_wrong"),
    ({"type": "str", "default": 3}, "state_default_wrong"),
    ({"type": "enum", "values": ["a", "b"], "default": "c"}, "state_default_wrong"),
    ({"type": "enum", "default": "a"}, "state_values_wrong"),        # an enum needs its values
    ({"type": "enum", "values": ["a"], "default": "a"}, "state_values_wrong"),  # at least two
    ({"type": "enum", "values": ["a", "a"], "default": "a"}, "state_values_wrong"),
    ({"type": "bool", "values": ["a", "b"], "default": False}, "state_values_wrong"),  # values only on an enum
    ({"type": "int", "default": 0, "reducer": "latch"}, "state_reducer_wrong"),
    ({"type": "bool", "default": False, "reducer": "add"}, "state_reducer_wrong"),
    ({"type": "str", "default": "a", "reducer": "add"}, "state_reducer_wrong"),
])
def test_state_entry_rules(entry, code):
    i = issue(doc(lambda d: d["state"].update(extra=entry)), code)
    assert i.path.startswith("state.extra")


def test_set_rules():
    i = issue(doc(lambda d: d["steps"]["front"]["set"]["handoff_lost_card"].update(nope=1)), "state_key_undeclared")
    assert i.path == "steps.front.set.handoff_lost_card.nope" and i.step == "front"
    i = issue(doc(lambda d: d["steps"]["front"]["set"]["handoff_lost_card"].update(tries=True)), "state_value_wrong")
    assert i.path == "steps.front.set.handoff_lost_card.tries" and "int" in i.message
    i = issue(doc(lambda d: d["steps"]["freeze_confirm"]["set"]["yes"].update(card_kind="gold")), "state_value_wrong")
    assert "debit, credit" in i.message
    i = issue(doc(lambda d: d["steps"]["front"]["set"].update(ok={"tries": 1})), "set_no_edge")
    assert i.path == "steps.front.set.ok"


def test_when_rules():
    i = issue(doc(lambda d: d["steps"]["lost_card"]["when"]["timeout"][0].update(key="nope")), "state_key_undeclared")
    assert i.path == "steps.lost_card.when.timeout.0.key"
    i = issue(doc(lambda d: d["steps"]["lost_card"]["when"]["timeout"][0].update(key="tries")), "when_not_bool")
    assert "tries" in i.message
    i = issue(doc(lambda d: d["steps"]["lost_card"]["when"]["max_turns"][0].update(eq="gold")), "state_value_wrong")
    assert i.path == "steps.lost_card.when.max_turns.0.eq"
    i = issue(doc(lambda d: d["steps"]["lost_card"]["when"].update(ok=[{"key": "asked_twice", "to": "bye"}])), "when_no_edge")
    assert i.path == "steps.lost_card.when.ok"
    i = issue(doc(lambda d: d["steps"]["lost_card"]["when"]["timeout"][0].update(to="ghost")), "target_missing")
    assert i.path == "steps.lost_card.when.timeout.0.to"
    i = issue(doc(lambda d: d["steps"]["lost_card"]["when"]["max_turns"].append(
        {"key": "card_kind", "eq": "credit", "to": "bye"})), "when_duplicate")
    assert i.path == "steps.lost_card.when.max_turns.2"


def test_a_step_reached_only_by_a_when_route_is_reachable():
    assert not [i for i in validate_structure(doc()) if i.code in ("unreachable", "no_exit")]


# ---- the call step -------------------------------------------------------------------------------------------------

def with_call(target="dispute_line", carry=("card_kind",)):
    def change(d):
        d["steps"]["handover"] = {"type": "call", "flow": target, "carry": list(carry), "on": {"error": "human"}}
        d["steps"]["lost_card"]["on"]["timeout"] = "handover"
    return change


def target_doc(flow="dispute_line", calls=None, state=None):
    d = loader._parse((ROOT / "flows/dispute_line/v001.yaml").read_text(), "yaml")
    d["flow"] = flow
    if state is not None or calls is not None:
        d["schema"] = 2
    if state is not None:
        d["state"] = state
    if calls is not None:
        d["steps"]["onward"] = {"type": "call", "flow": calls, "on": {"error": "human"}}
        d["steps"]["front"]["on"]["handoff_human"] = "onward"
    return load(d)


CARD_KIND = {"card_kind": {"type": "enum", "values": ["debit", "credit"], "default": "debit"}}


def test_call_step_loads_validates_and_is_graph_only():
    d = doc(with_call())
    assert d.steps["handover"].flow == "dispute_line" and d.steps["handover"].carry == ["card_kind"]
    assert validate_structure(d) == []
    found = {"dispute_line": target_doc(state=CARD_KIND)}
    assert validate_calls(d, found.get) == []


def test_call_carry_must_be_declared_here_and_there():
    i = issue(doc(with_call(carry=("nope",))), "state_key_undeclared")
    assert i.path == "steps.handover.carry.0"
    d = doc(with_call())
    found = validate_calls(d, {"dispute_line": target_doc()}.get)
    assert codes(found) == ["call_carry_wrong"] and found[0].path == "steps.handover.carry.0"
    other = {"card_kind": {"type": "enum", "values": ["debit", "gold"], "default": "debit"}}
    assert codes(validate_calls(d, {"dispute_line": target_doc(state=other)}.get)) == ["call_carry_wrong"]


def test_call_to_an_unknown_flow():
    found = validate_calls(doc(with_call(target="ghost_line")), {}.get)
    assert codes(found) == ["call_unknown_flow"] and found[0].path == "steps.handover.flow"
    assert "ghost_line" in found[0].message


def test_call_cycle():
    d = doc(with_call(carry=()))
    flows = {"dispute_line": target_doc(calls="card_kind_line")}
    found = validate_calls(d, lambda f: d if f == d.flow else flows.get(f))
    assert codes(found) == ["call_cycle"] and "card_kind_line, dispute_line, card_kind_line" in found[0].message
    selfcall = doc(with_call(target="card_kind_line", carry=()))
    assert codes(validate_calls(selfcall, lambda f: selfcall if f == selfcall.flow else None)) == ["call_cycle"]


def test_call_depth_over_three():
    d = doc(with_call(target="a_line", carry=()))
    chain = {"a_line": target_doc("a_line", calls="b_line"), "b_line": target_doc("b_line", calls="c_line"),
             "c_line": target_doc("c_line")}
    assert validate_calls(d, chain.get) == []  # three calls deep
    chain["c_line"] = target_doc("c_line", calls="d_line")
    chain["d_line"] = target_doc("d_line")
    found = validate_calls(d, chain.get)
    assert codes(found) == ["call_too_deep"] and "3" in found[0].message


def test_validate_checks_calls_only_with_a_resolver():
    d = doc(with_call(target="ghost_line", carry=()))
    assert validate(d).ok
    assert [i.code for i in validate(d, flows={}.get).issues] == ["call_unknown_flow"]


# ---- graph view round trip -----------------------------------------------------------------------------------------

def test_graph_view_round_trips_the_new_fields():
    d = doc(with_call())
    view = graph_view(d)
    assert view["state"]["card_kind"]["values"] == ["debit", "credit"]
    nodes = {n["id"]: n for n in view["nodes"]}
    assert nodes["front"]["set"] == {"handoff_lost_card": {"tries": 1, "note": "front_done"}}
    assert nodes["lost_card"]["when"]["timeout"] == [{"key": "asked_twice", "to": "human"}]
    assert from_graph_view(json.loads(json.dumps(view))) == d
    assert loader.sha256(from_graph_view(view)) == loader.sha256(d)


def test_graph_view_of_a_v1_doc_has_no_state_key():
    d, _ = loader.load_file(ROOT / "flows/dispute_line/v001.yaml")
    assert "state" not in graph_view(d)
    bad = copy.deepcopy(graph_view(d))
    bad["extra"] = 1
    with pytest.raises(FlowFormatError):
        from_graph_view(bad)


# ---- catalogue and walk --------------------------------------------------------------------------------------------

def test_step_catalogue_is_unchanged_but_for_the_call_type():
    from synapse.console.flows_api import step_types
    now = {t["type"]: t for t in step_types()}
    assert [t for t in step_types() if t["type"] != "call"] == BASELINE["step_types"]
    assert now["call"]["events"] == {"fixed": ["error"], "prefixes": []}
    assert [f["name"] for f in now["call"]["fields"]] == ["lines", "flow", "carry"]


def test_walk_covers_when_routes_and_call_steps():
    from synapse.flow import simulate
    from synapse.flow.catalogue import DEFAULT
    d = doc(with_call())
    on_edges = sum(len(s.on) for s in d.steps.values())
    routes = sum(len(rs) for s in d.steps.values() for rs in s.when.values())
    found = simulate.walk(d, DEFAULT)
    assert found.issues == [] and found.edges == found.edges_covered == on_edges + routes
