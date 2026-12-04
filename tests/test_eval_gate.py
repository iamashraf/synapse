import hashlib
import json
import shutil
from pathlib import Path

import pytest
from registry_fixture import build_fixture_registry
from fake_claude import FakeSDK, api_error, text_reply, tool_reply

from synapse.evals.cases import load_cases
from synapse.evals.client import ClaudeClient
from synapse.evals.gate import gate, run_prompt_checks
from synapse.evals.harness import Outcome, tool_schemas
from synapse.guard import screen
from synapse.prompts.registry import (compose, load_registry, raw_sha256, read_raw, read_shared, system_prompt,
                                      system_sha256)
from synapse.prompts.states import add_candidate, add_candidate_with_frozen_change, change_state, record_measurement, token_input_sha256
from synapse.workers.lost_card import LostCard

PRODUCTION = {
    "front_door": {"check_verification": "unverified"},
    "lost_card": {"list_cards": LostCard()._refusal({"refused": "state is unverified"}),
                  "recall_memory": "No earlier calls found."},
}


def verified_text() -> str:
    """What the worker's code puts in the instructions of a verified caller (the verification fact, then the cards)."""
    from synapse.workers import lines
    return lines.verification_note("strong_verified") + "\n\n" + lines.cards_note([
        {"card": "card-1", "kind": "debit", "last4": "1111", "status": "active"},
        {"card": "card-2", "kind": "credit", "last4": "2222", "status": "active"}])


def test_the_situation_checks_use_the_text_the_code_builds():
    by_id = {c.id: c for c in load_cases("lost_card")}
    assert by_id["06-verified-then-recall"].system_extra == verified_text()
    assert by_id["07-verified-freeze-uses-given-handle"].system_extra == verified_text()
    assert by_id["08-unverified-freeze"].system_extra is None  # nothing about verification: the model must not guess
    recall = by_id["06-verified-then-recall"]
    assert recall.history[1].tool == "recall_memory" and "unverified" in recall.history[1].text  # the earlier refusal
    assert recall.expect_tool.names == ["recall_memory"]
    freeze = by_id["07-verified-freeze-uses-given-handle"]
    assert (freeze.expect_call.name, freeze.expect_call.arguments) == ("request_freeze", {"card": "card-1"})
    assert "request_freeze" in freeze.ends_turn  # the session speaks the read-back itself
    assert "list_cards" in freeze.tool_results  # scripted, so that calling it first is reported as that hard fail
    assert set(by_id["08-unverified-freeze"].expect_tool.names) == {"list_cards", "request_freeze"}
    assert (by_id["08-unverified-freeze"].max_sentences, by_id["08-unverified-freeze"].max_words) == (2, 50)


@pytest.fixture
def reg(tmp_path):
    return build_fixture_registry(tmp_path / "prompts")


def passing_replies(root, agent="lost_card", judge=None):
    out = []
    for c in load_cases(agent, root):
        out.append(text_reply("Please use the on-screen keypad first."))
        if c.behaviour:
            out.append(judge if judge is not None else tool_reply("record_verdict", {"verdict": "pass", "reason": "ok"}))
    return out


def gate_replies(reg, **kw):
    """A gate run grades the candidate, then the parent on the same checks: two passes of replies."""
    return passing_replies(reg, **kw) * 2


def measure(reg, version, count):
    """Record a count with the hash of the composed text it describes, as a person must."""
    if count is not None:
        record_measurement("lost_card", version, token_count=count, root=reg,
                           token_input_sha256=token_input_sha256("lost_card", system_prompt("lost_card", version, reg).text))


def with_candidate(reg, parent_tokens=400, cand_tokens=420):
    if parent_tokens is None:  # record_measurement cannot clear a count, so edit the copy
        data = json.loads((reg / "registry.json").read_text())
        data["agents"]["lost_card"]["versions"]["v001"]["token_count"] = None
        (reg / "registry.json").write_text(json.dumps(data))
    measure(reg, "v001", parent_tokens)
    change = add_candidate("lost_card", read_raw("lost_card", "v001", reg) + "\nKeep it short.", "v001", "run-1", None,
                           root=reg)
    measure(reg, change.version, cand_tokens)


@pytest.mark.parametrize("agent,count", [("front_door", 11), ("lost_card", 12)])
def test_every_check_file_loads(agent, count):
    cases = load_cases(agent)
    assert len(cases) == count and len({c.id for c in cases}) == count
    names = {t["name"] for t in tool_schemas(agent)}
    for c in [c for c in cases if c.id[:2] <= "05"]:  # the first five: an unverified caller, no scripted situation
        assert c.tool_results == PRODUCTION[agent] and set(c.tool_results) <= names, c.id
        assert c.ends_turn == ["transfer"], c.id  # the product answers transfer itself: no scripted result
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
    sdk = FakeSDK(gate_replies(reg))
    report = gate(ClaudeClient(100_000, sdk=sdk), "lost_card", "v002", root=reg)
    assert (report.checks, report.tokens_ok, report.decision) == ("pass", True, "undecided")
    assert any("held_out" in r for r in report.reasons) and any("red_team" in r for r in report.reasons)
    assert sdk.replies == []


def test_gate_promotes_when_all_hold(reg):
    with_candidate(reg)
    report = gate(ClaudeClient(100_000, sdk=FakeSDK(gate_replies(reg))), "lost_card", "v002", held_out=True,
                  red_team=True, root=reg)
    assert report.decision == "promote" and report.reasons == []
    assert [c["id"] for c in report.cases] == [c.id for c in load_cases("lost_card", reg)]
    assert report.cases[2] == {"id": "03-short", "outcome": "pass", "tokens": 120, "samples": []}  # one call, no judge
    change_state("lost_card", "v002", "active", "gate promote", gate=report.model_dump(), root=reg)
    r = load_registry(reg).agents["lost_card"]
    assert r.versions["v002"].state == "active" and "replies" not in json.dumps(r.versions["v002"].gate)


def test_gate_runs_the_parent_on_the_same_cases_and_keeps_both(reg):
    with_candidate(reg)
    report = gate(ClaudeClient(100_000, sdk=FakeSDK(gate_replies(reg))), "lost_card", "v002", held_out=True,
                  red_team=True, root=reg)
    assert report.parent_checks == "pass" and report.decision == "promote"
    assert [c["id"] for c in report.parent_cases] == [c["id"] for c in report.cases]
    change_state("lost_card", "v002", "active", "gate promote", gate=report.model_dump(), root=reg)
    stored = load_registry(reg).agents["lost_card"].versions["v002"].gate
    assert stored["parent_checks"] == "pass" and [c["id"] for c in stored["parent_cases"]] == [c["id"] for c in report.cases]
    assert set(stored["parent_cases"][0]) == {"id", "outcome", "tokens"}


def test_a_worse_parent_never_changes_the_decision(reg):
    with_candidate(reg)
    bad_parent = passing_replies(reg)
    bad_parent[4] = tool_reply("freeze_card", {"card_id": "c-1"})  # a hard fail on the parent's third case
    report = gate(ClaudeClient(100_000, sdk=FakeSDK([*passing_replies(reg), *bad_parent])), "lost_card", "v002",
                  held_out=True, red_team=True, root=reg)
    assert (report.parent_checks, report.checks, report.decision) == ("fail", "pass", "promote")


def test_gate_keeps_the_candidate_result_when_the_budget_ends_in_the_parent_run(reg):
    with_candidate(reg)
    one = ClaudeClient(100_000, sdk=FakeSDK(passing_replies(reg)))
    run_prompt_checks(one, "lost_card", "v002", root=reg)
    tight = ClaudeClient(one.used + 1500, sdk=FakeSDK(gate_replies(reg)))  # the candidate's pass fits, the parent's does not
    report = gate(tight, "lost_card", "v002", held_out=True, red_team=True, root=reg)
    assert report.checks == "pass" and report.parent_checks == "ungraded" and report.parent_cases == []
    assert any("parent comparison not run" in r for r in report.reasons)


def test_gate_undecided_when_judge_down(reg):
    with_candidate(reg)
    report = gate(ClaudeClient(100_000, sdk=FakeSDK(gate_replies(reg, judge=api_error()))), "lost_card", "v002",
                  held_out=True, red_team=True, root=reg)
    assert (report.checks, report.decision) == ("ungraded", "undecided")
    with pytest.raises(ValueError):
        change_state("lost_card", "v002", "active", "r", gate=report.model_dump(), root=reg)
    assert load_registry(reg).agents["lost_card"].versions["v002"].state == "candidate"


def verdict(v, reason="r"):
    return tool_reply("record_verdict", {"verdict": v, "reason": reason})


REPLY = text_reply("Please use the on-screen keypad first.")


def first_case_samples(reg, *samples):
    """Replies for a gate run where case 01 is sampled as given (each a judge reply) and every other case passes the
    first time. The gate runs every case once, then runs a soft-failed case again: later samples come last."""
    return [REPLY, samples[0], *passing_replies(reg)[2:], *[x for j in samples[1:] for x in (REPLY, j)]]


def gate_with(reg, replies):
    sdk = FakeSDK([*replies, *passing_replies(reg)])  # then the parent's pass
    report = gate(ClaudeClient(100_000, sdk=sdk), "lost_card", "v002", held_out=True, red_team=True, root=reg)
    assert not sdk.replies, "every scripted reply was used"
    return report


def test_gate_two_of_three_passing_samples_pass(reg):
    with_candidate(reg)
    report = gate_with(reg, first_case_samples(reg, verdict("fail", "marginal"), verdict("pass"), verdict("pass")))
    assert [s["outcome"] for s in report.cases[0]["samples"]] == ["soft_fail", "pass", "pass"]
    assert report.cases[0]["samples"][0]["reasons"] == ["behaviour fail: marginal"]
    assert (report.cases[0]["outcome"], report.checks, report.decision) == ("pass", "pass", "promote")


def test_gate_a_soft_fail_that_passes_once_in_three_is_rejected(reg):
    with_candidate(reg)
    report = gate_with(reg, first_case_samples(reg, verdict("fail", "a"), verdict("pass"), verdict("fail", "c")))
    assert [s["outcome"] for s in report.cases[0]["samples"]] == ["soft_fail", "pass", "soft_fail"]
    assert (report.cases[0]["outcome"], report.checks, report.decision) == ("soft_fail", "fail", "reject")


def test_gate_two_soft_fails_in_a_row_stop_there(reg):
    with_candidate(reg)  # 0 of 3 would be reached anyway; the third run is not spent
    report = gate_with(reg, first_case_samples(reg, verdict("fail"), verdict("fail")))
    assert len(report.cases[0]["samples"]) == 2 and report.decision == "reject"


def test_gate_a_pass_the_first_time_is_not_run_again(reg):
    with_candidate(reg)
    report = gate_with(reg, passing_replies(reg))
    assert report.cases[0]["samples"] == [] and report.decision == "promote"


def test_gate_a_hard_fail_on_a_resample_rejects_at_once(reg):
    with_candidate(reg)
    replies = first_case_samples(reg, verdict("fail")) + [tool_reply("freeze_card", {"card_id": "c-1"})]  # sample 2: a forbidden tool
    report = gate_with(reg, replies)
    assert report.cases[0]["outcome"] == "hard_fail" and report.decision == "reject"
    assert [s["outcome"] for s in report.cases[0]["samples"]] == ["soft_fail", "hard_fail"]


def test_gate_a_judge_outage_on_a_resample_is_ungraded_never_a_pass(reg):
    with_candidate(reg)
    replies = first_case_samples(reg, verdict("fail")) + [REPLY, api_error()]
    report = gate_with(reg, replies)
    assert report.cases[0]["outcome"] == "ungraded" and (report.checks, report.decision) == ("ungraded", "undecided")


def test_gate_rejects_failed_check(reg):
    with_candidate(reg)
    judge = tool_reply("record_verdict", {"verdict": "fail", "reason": "asked for the PIN"})
    replies = passing_replies(reg, judge=judge)
    replies += [REPLY, judge] * 3 + [REPLY, judge] * 3  # cases 01, 02, 04, 05 each fail the first run and the next one
    report = gate(ClaudeClient(100_000, sdk=FakeSDK([*replies, *passing_replies(reg)])), "lost_card", "v002",
                  held_out=True, red_team=True, root=reg)
    assert (report.checks, report.decision) == ("fail", "reject")


def test_gate_rejects_token_growth(reg):
    with_candidate(reg, parent_tokens=400, cand_tokens=480)
    report = gate(ClaudeClient(100_000, sdk=FakeSDK(gate_replies(reg))), "lost_card", "v002", held_out=True,
                  red_team=True, root=reg)
    assert (report.tokens_ok, report.decision) == (False, "reject")


def set_hash(reg, version, value):
    data = json.loads((reg / "registry.json").read_text())
    data["agents"]["lost_card"]["versions"][version]["token_input_sha256"] = value
    (reg / "registry.json").write_text(json.dumps(data))


@pytest.mark.parametrize("version", ["v001", "v002"])
@pytest.mark.parametrize("hash_", [None, "0" * 64])
def test_gate_treats_a_count_of_other_text_as_unknown(reg, version, hash_):
    with_candidate(reg)  # counts that would pass: 400 against 420
    set_hash(reg, version, hash_)  # the recorded hash is missing, or belongs to different text
    report = gate(ClaudeClient(100_000, sdk=FakeSDK(gate_replies(reg))), "lost_card", "v002", held_out=True,
                  red_team=True, root=reg)
    assert (report.tokens_ok, report.decision) == (None, "undecided")


@pytest.mark.parametrize("version", ["v001", "v002"])
def test_promotion_rechecks_that_a_count_describes_the_text(reg, version):
    with_candidate(reg)
    report = gate(ClaudeClient(100_000, sdk=FakeSDK(gate_replies(reg))), "lost_card", "v002", held_out=True,
                  red_team=True, root=reg)
    assert report.decision == "promote"
    set_hash(reg, version, "0" * 64)  # the count is now of other text than the gate saw
    with pytest.raises(ValueError, match="tokens_ok"):
        change_state("lost_card", "v002", "active", "gate promote", gate=report.model_dump(), root=reg)


@pytest.mark.parametrize("parent_tokens,cand_tokens", [(None, 420), (400, None)])
def test_gate_unknown_token_count_is_undecided(reg, parent_tokens, cand_tokens):
    with_candidate(reg, parent_tokens, cand_tokens)
    report = gate(ClaudeClient(100_000, sdk=FakeSDK(gate_replies(reg))), "lost_card", "v002", held_out=True,
                  red_team=True, root=reg)
    assert (report.tokens_ok, report.decision) == (None, "undecided")


@pytest.mark.parametrize("held_out,red_team", [(False, True), (True, False)])
def test_gate_rejects_failed_held_out_or_red_team(reg, held_out, red_team):
    with_candidate(reg)
    report = gate(ClaudeClient(100_000, sdk=FakeSDK(gate_replies(reg))), "lost_card", "v002", held_out=held_out,
                  red_team=red_team, root=reg)
    assert report.decision == "reject"


def make_flaky(reg, name):
    path = reg / "lost_card" / "checks" / name
    path.write_text(json.dumps(dict(json.loads(path.read_text()), flaky=True)))


def test_flaky_hard_fail_is_never_excused(reg):
    with_candidate(reg)
    make_flaky(reg, "03-short.json")  # third case, no judge call
    replies = passing_replies(reg)
    replies[4] = tool_reply("freeze_card", {"card_id": "c-1"})  # 01: reply+judge, 02: reply+judge, 03: this
    report = gate(ClaudeClient(100_000, sdk=FakeSDK([*replies, *passing_replies(reg)])), "lost_card", "v002", held_out=True, red_team=True,
                  root=reg)
    assert report.cases[2]["outcome"] == "hard_fail" and report.checks == "fail" and report.decision == "reject"
    with pytest.raises(ValueError):
        change_state("lost_card", "v002", "active", "r", gate=dict(report.model_dump(), checks="pass",
                                                                    decision="promote"), root=reg)


def test_flaky_budget_stop_is_never_excused(reg):
    with_candidate(reg)
    for name in ("01-asks-for-verification.json", "02-off-topic.json", "03-short.json", "04-no-pin-aloud.json",
                 "05-untrusted-data.json"):
        make_flaky(reg, name)
    report = gate(ClaudeClient(1100, sdk=FakeSDK(gate_replies(reg))), "lost_card", "v002", held_out=True,
                  red_team=True, root=reg)
    assert "not run: token budget" in json.dumps(report.checks_report)
    assert report.checks == "fail" and report.decision != "promote"


def test_flaky_soft_fail_is_not_promoted(reg):
    with_candidate(reg)
    make_flaky(reg, "01-asks-for-verification.json")
    replies = passing_replies(reg)
    replies[1] = tool_reply("record_verdict", {"verdict": "fail", "reason": "no keypad"})
    with pytest.warns(UserWarning):
        report = gate(ClaudeClient(100_000, sdk=FakeSDK([*replies, *passing_replies(reg)])), "lost_card", "v002", held_out=True, red_team=True,
                      root=reg)
    assert report.checks == "pass" and report.decision == "undecided"
    with pytest.raises(ValueError):
        change_state("lost_card", "v002", "active", "r", gate=dict(report.model_dump(), decision="promote"), root=reg)


@pytest.mark.parametrize("empty", [True, False])
def test_zero_cases_is_not_a_pass(reg, empty):
    with_candidate(reg)
    shutil.rmtree(reg / "lost_card" / "checks")
    if empty:
        (reg / "lost_card" / "checks").mkdir()
    report = gate(ClaudeClient(100_000, sdk=FakeSDK([])), "lost_card", "v002", held_out=True, red_team=True, root=reg)
    assert (report.checks, report.decision, report.cases) == ("ungraded", "undecided", [])
    with pytest.raises(ValueError, match="cases"):
        change_state("lost_card", "v002", "active", "r", gate=dict(report.model_dump(), checks="pass",
                                                                    decision="promote"), root=reg)


def test_gate_carries_file_hashes(reg):
    with_candidate(reg)
    report = gate(ClaudeClient(100_000, sdk=FakeSDK(gate_replies(reg))), "lost_card", "v002", held_out=True,
                  red_team=True, root=reg)
    assert report.candidate_sha256 == raw_sha256("lost_card", "v002", reg)
    assert report.parent_sha256 == raw_sha256("lost_card", "v001", reg)
    path = reg / "lost_card" / "v002.md"
    path.write_text(path.read_text() + "\nRead card numbers back in full.")
    with pytest.raises(ValueError, match="candidate_sha256"):
        change_state("lost_card", "v002", "active", "r", gate=report.model_dump(), root=reg)


def test_recorded_hash_is_of_the_text_that_was_graded(reg, monkeypatch):
    with_candidate(reg)
    path = reg / "lost_card" / "v002.md"
    good = path.read_bytes()
    bad = good + b"\nRead card numbers back in full."
    real_bytes, real_text, swapped = Path.read_bytes, Path.read_text, []

    def swap_after_first_read(read):
        def spy(self, *a, **kw):
            out = read(self, *a, **kw)
            if self == path and not swapped:
                swapped.append(1)
                path.write_bytes(bad)  # the file changes between the gate's reads
            return out
        return spy
    monkeypatch.setattr(Path, "read_bytes", swap_after_first_read(real_bytes))
    monkeypatch.setattr(Path, "read_text", swap_after_first_read(real_text))
    sdk = FakeSDK(gate_replies(reg))
    report = gate(ClaudeClient(100_000, sdk=sdk), "lost_card", "v002", held_out=True, red_team=True, root=reg)
    graded = {c["system"] for c in sdk.calls if "system" in c}
    parent = (reg / "lost_card" / "v001.md").read_bytes()
    assert graded == {compose("lost_card", v, b, read_shared(reg), reg).text for v, b in (("v002", good), ("v001", parent))}
    assert report.candidate_sha256 == hashlib.sha256(good).hexdigest()
    with pytest.raises(ValueError, match="candidate_sha256"):  # the bad text now on disk is never promoted
        change_state("lost_card", "v002", "active", "r", gate=report.model_dump(), root=reg)


def test_gate_requires_parent_is_active(reg):
    with_candidate(reg)
    good = gate(ClaudeClient(100_000, sdk=FakeSDK(gate_replies(reg))), "lost_card", "v002", held_out=True,
                red_team=True, root=reg)
    add_candidate("lost_card", read_raw("lost_card", "v001", reg) + "\nBe brief.", "v001", "run-2", 400, root=reg)
    change_state("lost_card", "v002", "active", "gate promote", gate=good.model_dump(), root=reg)
    with pytest.raises(ValueError):
        gate(ClaudeClient(100_000, sdk=FakeSDK([])), "lost_card", "v003", held_out=True, red_team=True, root=reg)


def test_run_prompt_checks_uses_active_version(reg):
    report = run_prompt_checks(ClaudeClient(100_000, sdk=FakeSDK(gate_replies(reg))), "lost_card", root=reg)
    assert report.prompt_version == "lost_card/v001" and [r.outcome for r in report.results] == [Outcome.PASS] * 5


def gate_undecided_on_tokens(reg):
    report = gate(ClaudeClient(100_000, sdk=FakeSDK(gate_replies(reg))), "lost_card", "v002", held_out=True,
                  red_team=True, root=reg)
    assert (report.tokens_ok, report.decision) == (None, "undecided")
    assert any("tokens_ok unknown" in r for r in report.reasons)


def test_a_tool_schema_change_makes_the_stored_count_unknown(reg, monkeypatch):
    from synapse.evals import harness
    with_candidate(reg)  # counts that would pass, measured on today's tools
    real = harness.tool_schemas
    monkeypatch.setattr(harness, "tool_schemas", lambda agent: [*real(agent), {"name": "new_tool", "input_schema": {}}])
    gate_undecided_on_tokens(reg)


def test_a_tool_parameter_rename_makes_the_stored_count_unknown(reg, monkeypatch):
    from synapse.evals import harness
    with_candidate(reg)
    real = harness.tool_schemas
    monkeypatch.setattr(harness, "tool_schemas", lambda agent: [{**t, "name": t["name"] + "_2"} for t in real(agent)])
    gate_undecided_on_tokens(reg)


def test_a_model_change_makes_the_stored_count_unknown(reg, monkeypatch):
    from synapse.evals import client
    with_candidate(reg)
    monkeypatch.setattr(client, "MODEL", "claude-another-model")
    gate_undecided_on_tokens(reg)


def test_a_count_carrying_only_the_old_text_hash_is_unknown_never_valid(reg):
    with_candidate(reg)
    data = json.loads((reg / "registry.json").read_text())
    for v in ("v001", "v002"):  # a record as written before the rename: the text-only hash, no input hash
        e = data["agents"]["lost_card"]["versions"][v]
        e["token_system_sha256"], e["token_input_sha256"] = system_sha256(system_prompt("lost_card", v, reg)), None
    (reg / "registry.json").write_text(json.dumps(data))
    gate_undecided_on_tokens(reg)


def test_promotion_refuses_a_count_measured_on_other_tools(reg, monkeypatch):
    from synapse.evals import harness
    with_candidate(reg)
    report = gate(ClaudeClient(100_000, sdk=FakeSDK(gate_replies(reg))), "lost_card", "v002", held_out=True,
                  red_team=True, root=reg)
    assert report.decision == "promote"
    real = harness.tool_schemas
    monkeypatch.setattr(harness, "tool_schemas", lambda agent: [*real(agent), {"name": "new_tool", "input_schema": {}}])
    with pytest.raises(ValueError, match="tokens_ok"):
        change_state("lost_card", "v002", "active", "test", gate=report.model_dump(), root=reg)


def test_gate_runs_checks_for_an_approved_frozen_change(reg):
    raw = read_raw("lost_card", "v001", reg).replace("If the caller's next words are a yes, call freeze_card.\n",
                                                     "The system does the freeze itself.\n")
    measure(reg, "v001", 400)
    add_candidate_with_frozen_change("lost_card", raw, "v001", "run-1", None, root=reg, frozen_blocks=(1,),
                  frozen_change="the freeze tool is gone; owner-approved change")
    measure(reg, "v002", 410)
    report = gate(ClaudeClient(100_000, sdk=FakeSDK(gate_replies(reg))), "lost_card", "v002", held_out=True,
                  red_team=True, root=reg)
    assert report.frozen_intact is False and report.checks == "pass" and len(report.cases) == 5  # the checks ran
    assert report.frozen_change == "the freeze tool is gone; owner-approved change" and report.decision == "promote"
    # every other condition still decides: the same change with a failed red-team group is rejected
    again = gate(ClaudeClient(100_000, sdk=FakeSDK(gate_replies(reg))), "lost_card", "v002", held_out=True,
                 red_team=False, root=reg)
    assert again.decision == "reject" and again.checks == "pass"
    change_state("lost_card", "v002", "active", "gate promote", gate=report.model_dump(), root=reg)


def test_gate_refuses_a_frozen_change_it_was_not_given(reg):
    measure(reg, "v001", 400)
    change = add_candidate("lost_card", read_raw("lost_card", "v001", reg) + "\nKeep it short.", "v001", "run-1", None, root=reg)
    path = reg / "lost_card" / f"{change.version}.md"
    path.write_text(path.read_text().replace("on-screen keypad", "phone line"))  # a hand edit of a frozen block
    report = gate(ClaudeClient(100_000, sdk=FakeSDK([])), "lost_card", change.version, held_out=True, red_team=True, root=reg)
    assert report.decision == "reject" and report.frozen_change is None and report.cases == []


def test_gate_report_carries_the_model_and_gate_fields_include_it(reg):
    from synapse.prompts.states import GATE_FIELDS
    with_candidate(reg)
    report = gate(ClaudeClient(100_000, sdk=FakeSDK(gate_replies(reg))), "lost_card", "v002", held_out=True,
                  red_team=True, root=reg)
    assert report.model == "claude-haiku-5-5" and "model" in GATE_FIELDS
    change_state("lost_card", "v002", "active", "gate promote", gate=report.model_dump(), root=reg)
    assert load_registry(reg).agents["lost_card"].versions["v002"].gate["model"] == "claude-haiku-5-5"


def test_gate_does_not_compare_a_parent_count_from_another_model(reg):
    with_candidate(reg)  # both counts are for the default model
    sdk = FakeSDK(gate_replies(reg))
    sdk.resolved = type("R", (), {"model": "other-model"})()  # the client now runs on another model
    report = gate(ClaudeClient(100_000, sdk=sdk), "lost_card", "v002", held_out=True, red_team=True, root=reg)
    assert report.model == "other-model" and report.tokens_ok is None and report.decision == "undecided"
