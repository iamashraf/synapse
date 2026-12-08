"""One pin path: a flows/ line pins the agents its flow names from the studio bundle, as a studio line does, and the call's
first active agent is the flow's start agent."""
import pytest

from synapse.studio.api import staff
from test_studio_wiring import Wired, pinned, start


@pytest.fixture
def w(tmp_path, monkeypatch):
    monkeypatch.setattr(staff, "TEST_ENABLED", True)
    wired = Wired(tmp_path)  # its studio holds the seed agents, released through the ops
    yield wired
    wired.env.store.close()


def test_a_file_flow_naming_lost_card_pins_the_seeded_definition_at_start(w):
    w.publisher.run()
    c = w.callstate()
    f = pinned(w, start(c, line="main"))
    assert f["name"] == "lost_card_line" and "seq" not in f.get("studio", {})  # still a flows/ line
    agents = f["studio"]["agents"]
    assert {"front_door", "lost_card"} <= set(agents)
    assert agents["lost_card"]["version"] == w.env.store.active_version("agent", "lost_card").version


def test_record_active_is_the_flows_start_agent(w):
    w.publisher.run()
    c = w.callstate()
    r = start(c, line="main")
    call = w.app.state.calls[r.json()["call_id"]]
    assert call["record"].active == call["flow"]["doc"]["steps"][call["flow"]["pos"]["step"]]["agent"] == "front_door"


def test_with_no_bundle_a_line_naming_a_defined_agent_starts_with_no_flow_for_a_person(w):
    c = w.callstate()
    assert pinned(w, start(c, line="main")) is None


def test_a_file_flow_naming_an_agent_nobody_defines_starts_with_no_flow_for_a_person(w, monkeypatch):
    from synapse.callstate import app as app_mod
    real = app_mod.pin_file_flow

    def unknown(resolved, studio):
        steps = dict(resolved.doc.steps)
        sid = next(k for k, s in steps.items() if s.type == "agent")
        steps[sid] = steps[sid].model_copy(update={"agent": "nobody_here"})
        return real(type(resolved)(**{**resolved.__dict__, "doc": resolved.doc.model_copy(update={"steps": steps})}), studio)
    monkeypatch.setattr(app_mod, "pin_file_flow", unknown)
    c = w.callstate()
    r = start(c, line="main")
    call = w.app.state.calls[r.json()["call_id"]]
    assert call["flow"] is None and call["start_fault"] is True and call["record"].active == ""


def test_a_file_flow_step_granting_a_tool_its_agent_does_not_starts_with_no_flow_for_a_person(w, monkeypatch):
    """At call start the flows/ line is checked against the bundle's agents: a step tool the pinned definition does not
    grant makes the line unable to run."""
    from synapse.callstate import app as app_mod
    real = app_mod.pin_file_flow

    def widened(resolved, studio):
        steps = dict(resolved.doc.steps)
        sid = next(k for k, s in steps.items() if s.type == "agent" and s.agent == "front_door")
        steps[sid] = steps[sid].model_copy(update={"tools": [*steps[sid].tools, "list_cards"]})
        return real(type(resolved)(**{**resolved.__dict__, "doc": resolved.doc.model_copy(update={"steps": steps})}), studio)
    monkeypatch.setattr(app_mod, "pin_file_flow", widened)
    w.publisher.run()
    c = w.callstate()
    call = w.app.state.calls[start(c, line="main").json()["call_id"]]
    assert call["flow"] is None and call["start_fault"] is True


def test_a_call_step_into_a_file_flow_pins_the_targets_agents_from_the_bundle(w):
    """The graph engine's hop (graphexec._hop) into a flows/ target keeps a pin for every agent the target names, the same
    pin a flows/ line gets at start; before, the hop dropped the pins."""
    from synapse.callstate.app import hop_target
    w.publisher.run()
    w.callstate()
    version, _, doc, pin = hop_target("lost_card_line", w.snap, w.app.state.flows)
    assert version == "v001" and "seq" not in pin
    assert pin["agents"]["lost_card"]["version"] == w.env.store.active_version("agent", "lost_card").version
    assert set(pin["agents"]) == {s.agent for s in doc.steps.values() if s.type == "agent"}
