"""Studio flow and binding draft validators: adapters over synapse.flow, fixed codes, never a write."""
import copy

import pytest

from flow_fixtures import example_data
from synapse.studio import service
from seeded import activeset as seeded_activeset  # the built-in tools and the seed agents
from synapse.studio.store import Store

ACTIVE = seeded_activeset()
BIND = {"line": "main", "flow": "lost_card_flow", "version": "v001", "number": None, "label": "Main line", "exposure": "public"}


@pytest.fixture
def store(tmp_path):
    s = Store(tmp_path / "s.db")
    yield s
    s.close()


@pytest.fixture
def validators(store):
    return service.make_validators(store)


def codes(issues):
    return [i.code for i in issues]


def seed(store, state="active", name="lost_card_flow"):
    v = store.add_version("flow", name, example_data(), parent=None, locks=None, compiled_sha256=None, actor="adm-0101")
    store.set_state("flow", name, v.version, state, None)
    return v


def bad_flow(fn):
    d = copy.deepcopy(example_data())
    fn(d)
    return d


def test_valid_flow_passes(validators):
    assert validators["flow"](example_data(), ACTIVE) == []


def test_flow_with_a_dangling_edge_is_refused(validators):
    step = next(iter(example_data()["steps"]))
    d = bad_flow(lambda d: d["steps"][step]["on"].update(ok="nowhere"))
    assert codes(validators["flow"](d, ACTIVE))


def test_flow_with_an_unknown_start_is_refused(validators):
    assert codes(validators["flow"](bad_flow(lambda d: d.update(start="ghost")), ACTIVE))


def test_flow_naming_a_tool_outside_the_catalogue_is_refused(validators):
    def add_tool(d):
        s = next(s for s in d["steps"].values() if s["type"] == "agent")
        s["tools"] = [*s.get("tools", []), "no_such_tool"]
    assert "unknown_tool" in codes(validators["flow"](bad_flow(add_tool), ACTIVE))


def test_flow_that_does_not_load_gets_the_flow_format_code_and_no_draft_text(validators):
    out = validators["flow"]({"schema": 1, "bogus": "SECRET-TEXT", "SECRET-KEY": 1}, ACTIVE)
    assert set(codes(out)) == {"flow_format"} and "SECRET" not in repr(out) and "bogus" not in repr(out)


def test_flow_with_a_capitalised_step_id_names_the_id_rule_but_not_the_id(validators):
    def cap(d):
        d["steps"]["Greeter"] = d["steps"].pop(d["start"])
        d["start"] = "Greeter"
    out = validators["flow"](bad_flow(cap), ACTIVE)
    assert codes(out) == ["flow_format", "flow_format"] and "Greeter" not in repr(out)
    assert {i.path for i in out} == {"start", "steps"}
    assert all("does not match [a-z][a-z0-9_]{0,23}" in i.message and len(i.message) <= 80 for i in out)


def test_flow_with_an_unknown_step_type_does_not_quote_it(validators):
    out = validators["flow"](bad_flow(lambda d: d["steps"][d["start"]].update(type="SECRET-TYPE")), ACTIVE)
    assert set(codes(out)) == {"flow_format"} and "SECRET" not in repr(out)


def test_valid_binding_passes(validators, store):
    seed(store)
    assert validators["binding"](BIND, ACTIVE) == []


@pytest.mark.parametrize("over,code", [({"flow": "ghost_flow"}, "flow_unknown"), ({"version": "v009"}, "flow_unknown")])
def test_binding_to_an_unknown_flow_or_version_is_refused(validators, store, over, code):
    seed(store)
    assert codes(validators["binding"](BIND | over, ACTIVE)) == [code]


def test_binding_to_a_candidate_version_is_refused(validators, store):
    seed(store, state="candidate")
    assert codes(validators["binding"](BIND, ACTIVE)) == ["flow_not_bindable"]


@pytest.mark.parametrize("state", ["active", "retired"])
def test_binding_to_a_version_that_no_longer_checks_is_refused(validators, store, state):
    """A bound version serves calls whatever its state: the reader runs the flow check on it and drops the line when it
    fails (no exemption for a retired version), so binding refuses it first."""
    def open_dispute(d):
        next(s for s in d["steps"].values() if s["type"] == "agent")["tools"].append("open_dispute")
    v = store.add_version("flow", "lost_card_flow", bad_flow(open_dispute), parent=None, locks=None, compiled_sha256=None,
                          actor="adm-0101")
    store.set_state("flow", "lost_card_flow", v.version, state, None)
    assert codes(validators["binding"](BIND, ACTIVE)) == ["flow_invalid"]


@pytest.mark.parametrize("over", [{"line": "Bad Line"}, {"label": ""}, {"number": "abc"}, {"exposure": "world"}, {"extra": 1}])
def test_binding_with_a_bad_shape_is_refused(validators, store, over):
    seed(store)
    assert codes(validators["binding"](BIND | over, ACTIVE)) == ["schema"]


def test_binding_without_a_line_is_refused(validators, store):
    seed(store)
    assert codes(validators["binding"]({k: v for k, v in BIND.items() if k != "line"}, ACTIVE)) == ["schema"]


def test_unknown_kind_still_fails_closed(validators, store):
    from synapse.studio.store import KINDS
    assert set(validators) == set(KINDS)
    from synapse.studio.assistant.staging import Staging
    stg = Staging.__new__(Staging)
    from synapse.studio.ops import Studio
    stg.studio = type("S", (), {"validators": validators, "activeset": staticmethod(lambda: ACTIVE), "check": Studio.check})()
    stg.checks = service.make_draft_checks(store)
    stg.session_activeset = lambda sid: ACTIVE
    assert codes(stg._validate("widget", "w_one", {}, "s1")) == ["no_validator"]


def test_validating_never_activates_or_writes(validators, store, tmp_path, monkeypatch):
    from synapse.flow import store as flow_store
    from synapse.flow import lines
    monkeypatch.setattr(flow_store, "FLOWS_ROOT", tmp_path / "flows")
    monkeypatch.setattr(lines, "FLOWS_ROOT", tmp_path / "flows")
    before = [(v.kind, v.name, v.version, v.state) for v in store.all_active()]
    validators["flow"](example_data(), ACTIVE)
    validators["binding"](BIND, ACTIVE)
    assert not (tmp_path / "flows").exists() and not (tmp_path / "flows").is_dir() and before == [(v.kind, v.name, v.version, v.state) for v in store.all_active()]
    assert store.list_drafts("flow", after=None, limit=10).items == ()


def live_binding(store, line, number):
    v = store.add_version("binding", line, BIND | {"line": line, "number": number}, parent=None, locks=None,
                          compiled_sha256=None, actor="adm-0101")
    store.set_state("binding", line, v.version, "active", None)


def test_binding_whose_number_another_active_line_holds_is_refused(validators, store):
    seed(store)
    live_binding(store, "other", "+15550000009")
    assert codes(validators["binding"](BIND | {"number": "15550000009"}, ACTIVE)) == ["number_clash"]
    assert validators["binding"](BIND | {"number": "15550000008"}, ACTIVE) == []


def test_a_new_version_of_the_same_line_may_keep_its_number(validators, store):
    seed(store)
    live_binding(store, "main", "+15550000009")
    assert validators["binding"](BIND | {"number": "+15550000009"}, ACTIVE) == []
