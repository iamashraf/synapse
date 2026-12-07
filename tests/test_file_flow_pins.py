"""One pin path: a flows/ line pins the agents its flow names from the studio bundle, as a studio line does, and the call's
first active agent is the flow's start agent."""
import pytest

from synapse.studio import bundle, seed
from synapse.studio.api import staff
from test_studio_wiring import Wired, pinned, start


@pytest.fixture
def w(tmp_path, monkeypatch):
    monkeypatch.setattr(staff, "TEST_ENABLED", True)
    wired = Wired(tmp_path)
    wired.env.s.activeset = lambda: bundle.store_activeset(wired.env.store)  # as build_service wires it
    yield wired
    wired.env.store.close()


def test_a_file_flow_naming_lost_card_pins_the_seeded_definition_at_start(w):
    seed.seed(w.env.s)
    c = w.callstate()
    f = pinned(w, start(c, line="main"))
    assert f["name"] == "lost_card_line" and "seq" not in f.get("studio", {})  # still a flows/ line
    agents = f["studio"]["agents"]
    assert {"front_door", "lost_card"} <= set(agents)
    assert agents["lost_card"]["version"] == w.env.store.active_version("agent", "lost_card").version


def test_record_active_is_the_flows_start_agent(w):
    c = w.callstate()
    r = start(c, line="main")
    call = w.app.state.calls[r.json()["call_id"]]
    assert call["record"].active == call["flow"]["doc"]["steps"][call["flow"]["pos"]["step"]]["agent"] == "front_door"


def test_with_no_bundle_a_built_in_is_still_served_and_nothing_is_pinned(w):
    c = w.callstate()
    f = pinned(w, start(c, line="main"))
    assert "studio" not in f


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
