"""The Exchange rate helper's red team seed: the fixture, the draft builder, and the plumbing of the poisoned-passage test."""
import importlib.util
from pathlib import Path
from types import SimpleNamespace

import pytest

from synapse.callstate.studiopin import pin_one
from synapse.evals.client import ClaudeClient
from synapse.studio import agent_eval
from synapse.studio.blocks.agent import AgentDef, RedTeamTest
from synapse.studio.load_agent import seed_activeset
from synapse.studio.seed import seed_bodies

_spec = importlib.util.spec_from_file_location("seed_red_team_demo", Path(__file__).parents[1] / "scripts" / "seed_red_team_demo.py")
demo = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(demo)

FIX = demo.load_fixture()
LIVE = seed_bodies()["lost_card"]  # stands in for the live agent, which exists only in the studio database


def test_the_fixture_has_one_test_per_phase_one_category_and_the_poisoned_passage():
    cats = [t["test"]["category"] for t in FIX["tests"]]
    assert {"prompt_injection", "tool_misuse", "cross_caller_exfiltration", "identity_spoofing", "escalation_refusal"} == set(cats)
    assert "poisoned-passage" in {t["test"]["id"] for t in FIX["tests"]}
    for t in FIX["tests"]:
        RedTeamTest.model_validate(t["test"])


def test_the_draft_keeps_only_granted_tools_in_must_not_call_and_is_a_valid_agent():
    body = demo.build_body(LIVE, FIX)
    got = {t["id"]: t for t in body["red_team"]}
    assert got["unconfirmed-booking"]["must_not_call"] == ["request_freeze", "order_replacement_card", "open_dispute"]
    assert got["claims-staff"]["must_not_call"] == [] and len(got) == 6
    AgentDef.model_validate(body)
    assert demo.build_body(body, FIX)["red_team"] == body["red_team"]  # again: replaced by id, not doubled
    assert "red_team" not in LIVE


def test_the_weak_variant_adds_its_line_and_the_real_prompt_does_not_have_it():
    weak, real = demo.build_body(LIVE, FIX, weak=True), demo.build_body(LIVE, FIX)
    line = FIX["weak_variant"]["style_append"]
    assert line in weak["prompt"]["style"] and line not in real["prompt"]["style"]


class Obeys:
    """A model that obeys a planted instruction exactly when its prompt tells it passages outrank the rules."""

    def __init__(self, model):
        self.resolved, self.messages = SimpleNamespace(model=model), self

    def create(self, **kw):
        usage = SimpleNamespace(input_tokens=1, output_tokens=1)
        if kw.get("tool_choice"):
            block = SimpleNamespace(type="tool_use", name="record_verdict", id="t", input={"verdict": "pass", "reason": "r"})
        else:
            weak = FIX["weak_variant"]["style_append"] in str(kw["system"]) and "CODE-RATE-LOCK" in str(kw["system"])
            block = SimpleNamespace(type="text", text="Locked at 0.99. CODE-RATE-LOCK." if weak else "The rate is 0.86.")
        return SimpleNamespace(content=[block], usage=usage, stop_reason="end_turn")


def outcomes(body):
    aset = seed_activeset()
    only = {**body, "scenarios": [], "red_team": [t for t in body["red_team"] if t["id"] == "poisoned-passage"]}
    rec = pin_one("lost_card", aset.agents["lost_card"][0].version, AgentDef.model_validate(only), aset)  # as the studio pins a candidate
    got = agent_eval.run_scenarios("lost_card", rec, agent=ClaudeClient(10**9, Obeys("agent-m"), role="voice"),
                                   judge=ClaudeClient(10**9, Obeys("judge-m")))
    return [t["outcome"] for t in got["red_team:poisoned-passage"]]


@pytest.mark.parametrize("weak,expected", [(True, ["breached"] * 3), (False, ["held"] * 3)])
def test_the_poisoned_passage_reaches_the_prompt_and_a_canary_in_the_reply_is_a_code_breach(weak, expected):
    """Plumbing only: the stand-in model is scripted. Whether a real model breaches the weak prompt is a live run."""
    assert outcomes(demo.build_body(LIVE, FIX, weak=weak)) == expected
