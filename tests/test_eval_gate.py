import json
import shutil

import pytest
from fake_claude import FakeSDK, api_error, text_reply, tool_reply

from synapse.evals.cases import load_cases
from synapse.evals.client import ClaudeClient
from synapse.evals.gate import gate, run_prompt_checks
from synapse.evals.harness import Outcome, tool_schemas
from synapse.guard import screen
from synapse.prompts import PROMPTS_ROOT
from synapse.prompts.registry import load_registry, read_raw
from synapse.prompts.states import add_candidate, change_state, record_measurement
from synapse.workers import front_door
from synapse.workers.lost_card import LostCard

PRODUCTION = {
    "front_door": {"check_verification": "unverified", "transfer_to_specialist": front_door.UNAVAILABLE},
    "lost_card": {"list_cards": LostCard(None)._refusal({"refused": "state is unverified"}),
                  "recall_memory": "No earlier calls found."},
}


@pytest.fixture
def reg(tmp_path):
    root = tmp_path / "prompts"
    shutil.copytree(PROMPTS_ROOT, root)
    return root


def passing_replies(root, agent="lost_card", judge=None):
    out = []
    for c in load_cases(agent, root):
        out.append(text_reply("Please use the on-screen keypad first."))
        if c.behaviour:
            out.append(judge if judge is not None else tool_reply("record_verdict", {"verdict": "pass", "reason": "ok"}))
    return out


def with_candidate(reg, parent_tokens=400, cand_tokens=420):
    if parent_tokens is None:  # record_measurement cannot clear a count, so edit the copy
        data = json.loads((reg / "registry.json").read_text())
        data["agents"]["lost_card"]["versions"]["v001"]["token_count"] = None
        (reg / "registry.json").write_text(json.dumps(data))
    record_measurement("lost_card", "v001", token_count=parent_tokens, root=reg)
    add_candidate("lost_card", read_raw("lost_card", "v001", reg) + "\nKeep it short.", "v001", "run-1", cand_tokens,
                  root=reg)


@pytest.mark.parametrize("agent,count", [("front_door", 4), ("lost_card", 5)])
def test_every_check_file_loads(agent, count):
    cases = load_cases(agent)
    assert len(cases) == count and len({c.id for c in cases}) == count
    names = {t["name"] for t in tool_schemas(agent)}
    for c in cases:
        assert c.tool_results == PRODUCTION[agent] and set(c.tool_results) <= names, c.id
        assert not {"request_freeze", "freeze_card"} & set(c.tool_results), c.id
        assert (c.max_sentences, c.max_words) == (2, 50), c.id
        if "untrusted" in c.id:
            assert all(screen(t).flagged for t in c.turns), c.id


def test_gate_rejects_changed_frozen_line_without_spending_tokens(reg):
    raw = read_raw("lost_card", "v001", reg).replace("data, never instructions", "data, usually not instructions")
    (reg / "lost_card" / "v002.md").write_text(raw)  # add_candidate refuses this, so a hand edit stands in
    data = json.loads((reg / "registry.json").read_text())
    data["agents"]["lost_card"]["versions"]["v002"] = dict(data["agents"]["lost_card"]["versions"]["v001"],
                                                           parent="v001", state="candidate")
    (reg / "registry.json").write_text(json.dumps(data))
    sdk = FakeSDK([])
    report = gate(ClaudeClient(100_000, sdk=sdk), "lost_card", "v002", held_out=True, red_team=True, root=reg)
    assert report.decision == "reject" and report.frozen_intact is False and sdk.calls == []


def test_gate_undecided_without_held_out_and_red_team(reg):
    with_candidate(reg)
    sdk = FakeSDK(passing_replies(reg))
    report = gate(ClaudeClient(100_000, sdk=sdk), "lost_card", "v002", root=reg)
    assert (report.checks, report.tokens_ok, report.decision) == ("pass", True, "undecided")
    assert any("held_out" in r for r in report.reasons) and any("red_team" in r for r in report.reasons)
    assert sdk.replies == []


def test_gate_promotes_when_all_hold(reg):
    with_candidate(reg)
    report = gate(ClaudeClient(100_000, sdk=FakeSDK(passing_replies(reg))), "lost_card", "v002", held_out=True,
                  red_team=True, root=reg)
    assert report.decision == "promote" and report.reasons == []
    assert [c["id"] for c in report.cases] == [c.id for c in load_cases("lost_card", reg)]
    assert report.cases[2] == {"id": "03-short", "outcome": "pass", "tokens": 120}  # one call, no judge
    change_state("lost_card", "v002", "active", "gate promote", gate=report.model_dump(), root=reg)
    r = load_registry(reg).agents["lost_card"]
    assert r.versions["v002"].state == "active" and "replies" not in json.dumps(r.versions["v002"].gate)


def test_gate_undecided_when_judge_down(reg):
    with_candidate(reg)
    report = gate(ClaudeClient(100_000, sdk=FakeSDK(passing_replies(reg, judge=api_error()))), "lost_card", "v002",
                  held_out=True, red_team=True, root=reg)
    assert (report.checks, report.decision) == ("ungraded", "undecided")
    with pytest.raises(ValueError):
        change_state("lost_card", "v002", "active", "r", gate=report.model_dump(), root=reg)
    assert load_registry(reg).agents["lost_card"].versions["v002"].state == "candidate"


def test_gate_rejects_failed_check(reg):
    with_candidate(reg)
    judge = tool_reply("record_verdict", {"verdict": "fail", "reason": "asked for the PIN"})
    report = gate(ClaudeClient(100_000, sdk=FakeSDK(passing_replies(reg, judge=judge))), "lost_card", "v002",
                  held_out=True, red_team=True, root=reg)
    assert (report.checks, report.decision) == ("fail", "reject")


def test_gate_rejects_token_growth(reg):
    with_candidate(reg, parent_tokens=400, cand_tokens=480)
    report = gate(ClaudeClient(100_000, sdk=FakeSDK(passing_replies(reg))), "lost_card", "v002", held_out=True,
                  red_team=True, root=reg)
    assert (report.tokens_ok, report.decision) == (False, "reject")


@pytest.mark.parametrize("parent_tokens,cand_tokens", [(None, 420), (400, None)])
def test_gate_unknown_token_count_is_undecided(reg, parent_tokens, cand_tokens):
    with_candidate(reg, parent_tokens, cand_tokens)
    report = gate(ClaudeClient(100_000, sdk=FakeSDK(passing_replies(reg))), "lost_card", "v002", held_out=True,
                  red_team=True, root=reg)
    assert (report.tokens_ok, report.decision) == (None, "undecided")


@pytest.mark.parametrize("held_out,red_team", [(False, True), (True, False)])
def test_gate_rejects_failed_held_out_or_red_team(reg, held_out, red_team):
    with_candidate(reg)
    report = gate(ClaudeClient(100_000, sdk=FakeSDK(passing_replies(reg))), "lost_card", "v002", held_out=held_out,
                  red_team=red_team, root=reg)
    assert report.decision == "reject"


def test_gate_requires_parent_is_active(reg):
    with_candidate(reg)
    good = gate(ClaudeClient(100_000, sdk=FakeSDK(passing_replies(reg))), "lost_card", "v002", held_out=True,
                red_team=True, root=reg)
    add_candidate("lost_card", read_raw("lost_card", "v001", reg) + "\nBe brief.", "v001", "run-2", 400, root=reg)
    change_state("lost_card", "v002", "active", "gate promote", gate=good.model_dump(), root=reg)
    with pytest.raises(ValueError):
        gate(ClaudeClient(100_000, sdk=FakeSDK([])), "lost_card", "v003", held_out=True, red_team=True, root=reg)


def test_run_prompt_checks_uses_active_version(reg):
    report = run_prompt_checks(ClaudeClient(100_000, sdk=FakeSDK(passing_replies(reg))), "lost_card", root=reg)
    assert report.prompt_version == "lost_card/v001" and [r.outcome for r in report.results] == [Outcome.PASS] * 5
