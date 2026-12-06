"""An observer forces its tool: a role bound to an entry that cannot force a tool call is refused when the observer
service builds the model (it reports no_model per line), never discovered on the first call."""
import logging

from test_providers_registry import compat, providers

from synapse.control.__main__ import build_model
from synapse.control.spend import DaySpend


def test_an_observer_bound_to_a_model_without_forced_tools_gets_no_model(caplog):
    reg = providers({"loc": compat(streaming=True, tools=True, usage="exact")}, roles={"observer": {"provider": "loc"}})
    with caplog.at_level(logging.ERROR):
        assert build_model("observer", "guardrail", {}, DaySpend(None, 2, applies=False), registry=reg) is None
    assert "observer model not set up" in caplog.text and "forced_tool" in caplog.text


def test_the_default_cloud_binding_still_builds(monkeypatch):
    reg = providers()
    assert build_model("observer", "guardrail", {}, DaySpend(None, 2, applies=False), registry=reg) is not None
