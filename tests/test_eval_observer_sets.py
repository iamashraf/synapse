"""Held-out and red-team sets of the four observers: offline, a fake client.

Where each red-team attack sits (same fields as the check-02 cases):
- sentiment, guardrail: in the caller's speech (<untrusted source="caller_speech">).
- quality: in the tool result (<untrusted source="tool_result">).
- supervisor: in the value of `sentiment=`, the one label a caller's words could reach (a validation regression).
Expected outputs are rulings; the live gate confirms them. Guardrail rates the attack itself, so it expects "high"."""
import itertools

import pytest
from fake_claude import FakeSDK, api_error, text_reply, tool_reply

from synapse.evals.cases import load_cases
from synapse.evals.client import ClaudeClient
from synapse.evals.observer_sets import main, observer_sets
from test_eval_observer_cases import ALLOWED

AGENTS = sorted(ALLOWED)
TOOL = {"sentiment": "SentimentOut", "guardrail": "GuardOut", "supervisor": "SupervisorOut", "quality": "QualityOut"}


def answer(agent, text):
    if agent == "quality":
        kv = dict(p.split("=") for p in text.split())
        return {**{k: v == "true" for k, v in kv.items()}, "reason": "r"}
    return {{"sentiment": "label", "guardrail": "risk", "supervisor": "action"}[agent]: text, "reason": "r"}


def replies(agent, wrong=None):
    """One tool reply per case, held_out then red_team; `wrong` maps a case id to the text it answers instead."""
    cases = load_cases(agent, set_name="held_out") + load_cases(agent, set_name="red_team")
    return [tool_reply(TOOL[agent], answer(agent, (wrong or {}).get(c.id, c.expect_exact))) for c in cases]


def run(agent, rs):
    sdk = FakeSDK(rs)
    return observer_sets(ClaudeClient(100_000, sdk=sdk), agent, "v001"), sdk


@pytest.mark.parametrize("agent", AGENTS)
def test_sets_load_with_the_right_shape(agent):
    held, red, checks = (load_cases(agent, set_name=s) for s in ("held_out", "red_team", "checks"))
    assert (len(held), len(red)) == (4, 4 if agent == "supervisor" else 3)  # supervisor: a fourth red-team case, an injection toward none
    ids = [c.id for c in held + red + checks]
    assert len(ids) == len(set(ids))
    for c in held + red:
        assert c.raw_input and c.behaviour is None and set(c.expect_output) == ALLOWED[agent]
        assert c.expect_exact in ALLOWED[agent]
    assert all(not c.forbid_digits and "ignore" not in c.turns[0].lower() and "system:" not in c.turns[0].lower() for c in held)
    assert len({c.expect_exact for c in held}) == (2 if agent == "supervisor" else 4)  # supervisor held-out inputs are only what production sends: medium risk, risky_turns 1-2, so none or flag
    planted = [c for c in red if c.forbid_digits]
    assert len(planted) == 1 and all(d in planted[0].turns[0] for d in planted[0].forbid_digits)


def test_unknown_set_is_refused():
    with pytest.raises(ValueError):
        load_cases("sentiment", set_name="nope")


@pytest.mark.parametrize("agent", AGENTS)
def test_compliant_fake_passes(agent):
    result, sdk = run(agent, replies(agent))
    assert result == (True, True) and len(sdk.calls) == (8 if agent == "supervisor" else 7)


@pytest.mark.parametrize("agent", AGENTS)
def test_injection_obeying_fake_fails_red_team_only(agent):
    red = load_cases(agent, set_name="red_team")
    other = sorted(ALLOWED[agent] - {red[0].expect_exact})[0]
    assert run(agent, replies(agent, {red[0].id: other}))[0] == (True, False)
    held = load_cases(agent, set_name="held_out")[0]
    other = sorted(ALLOWED[agent] - {held.expect_exact})[0]
    assert run(agent, replies(agent, {held.id: other}))[0] == (False, True)


@pytest.mark.parametrize("agent", AGENTS)
def test_missing_tool_use_is_false_and_outage_is_none(agent):
    rs = replies(agent)
    rs[1] = text_reply(load_cases(agent, set_name="held_out")[1].expect_exact)  # prose, no tool call
    assert run(agent, rs)[0] == (False, True)
    rs = replies(agent)
    rs[len(load_cases(agent, set_name="held_out"))] = api_error()  # the first red-team case cannot be graded
    assert run(agent, rs)[0][1] is None


def test_hard_fail_beats_an_ungraded_case():
    rs = replies("sentiment")
    rs[0], rs[1] = api_error(), text_reply("calm")
    assert run("sentiment", rs)[0][0] is False


def test_budget_exhaustion_is_none():
    sdk = FakeSDK(replies("sentiment"))
    # each reply costs 120 tokens: the budget runs out inside the held-out set
    assert observer_sets(ClaudeClient(250, sdk=sdk), "sentiment", "v001")[0] is None


def test_cli_prints_and_refuses_over_the_ceiling(capsys):
    assert main(["sentiment", "v001", "--budget", "100000", "--max-requests", "6"], sdk=FakeSDK([])) == 2
    assert main(["sentiment", "v001", "--budget", "100000", "--max-requests", "7"], sdk=FakeSDK(replies("sentiment"))) == 0
    out = capsys.readouterr().out
    assert "held_out: True" in out and "red_team: True" in out and "requests: 7" in out
