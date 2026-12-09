"""The demo fault switch: off unless SYNAPSE_DEMO_SEED=1 and DEMO_FAULT_FLOWS names the call's flow. Then the first model
request of a call goes to a person, once, and the model is not asked."""
from types import SimpleNamespace

import pytest
from fake_llm import say
from session_harness import harness

from synapse.workers import base
from synapse.workers.base import demo_fault


def deps(flow="general_line"):
    return SimpleNamespace(engine=SimpleNamespace(view=SimpleNamespace(flow=flow)))


@pytest.mark.parametrize("env", [{}, {"DEMO_FAULT_FLOWS": "general_line"}, {"SYNAPSE_DEMO_SEED": "1"},
                                 {"SYNAPSE_DEMO_SEED": "1", "DEMO_FAULT_FLOWS": "person_line"}])
def test_it_is_off_unless_both_are_set_and_the_flow_matches(monkeypatch, env):
    for k in ("SYNAPSE_DEMO_SEED", "DEMO_FAULT_FLOWS"):
        monkeypatch.delenv(k, raising=False)
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    assert demo_fault(deps()) is False


def test_it_fires_once_per_call(monkeypatch):
    monkeypatch.setenv("SYNAPSE_DEMO_SEED", "1")
    monkeypatch.setenv("DEMO_FAULT_FLOWS", "person_line,general_line")
    d = deps()
    assert [demo_fault(d), demo_fault(d)] == [True, False]
    assert demo_fault(deps()) is True  # the next call


def test_a_faulted_call_goes_to_a_person_and_the_model_is_not_asked(tmp_path, monkeypatch):
    asked, rows = [], []

    async def escalate(trigger, reason, attachment):
        asked.append((trigger, reason))
        return {"mode": "waiting", "directives": [{"seq": 1, "key": "queued"}]}
    h = harness(tmp_path, responses=[say("hello", "Hi.")])
    h.deps.client.escalate = escalate
    monkeypatch.setattr(base, "demo_fault", lambda deps: True)
    monkeypatch.setattr(base, "audit_rows", lambda call_id, agent, r: rows.extend(r))
    h.run("hello")
    assert asked == [("ai_flag", "cannot_help")] and rows == [("turn.model", "error", "model_failed")]
    assert not h.deps.end_reason
