import json
import os
import stat

import pytest
from fake_claude import FakeSDK, text_reply, tool_reply
from test_eval_gate import gate_replies, passing_replies, with_candidate
from test_prompts import reg  # noqa: F401  (a fixture)

from synapse.evals.client import ClaudeClient
from synapse.evals.promote import main, promote
from synapse.prompts.registry import load_registry


def state(reg):
    return load_registry(reg).agents["lost_card"].versions["v002"].state


def run(reg, replies, tmp_path, **kw):
    kw = {"held_out": True, "red_team": True, **kw}
    return promote(ClaudeClient(100_000, sdk=FakeSDK(replies)), "lost_card", "v002", root=reg,
                   results_dir=tmp_path / "results", **kw)


def report_files(tmp_path):
    return sorted((tmp_path / "results").glob("gate-lost_card-v002-*.json"))


def test_promote_activates_and_returns_the_change(reg, tmp_path):
    with_candidate(reg)
    report, change = run(reg, gate_replies(reg), tmp_path)
    assert report.decision == "promote" and state(reg) == "active"
    assert change.to_state == "active" and change.message.startswith("prompts: lost_card v002 candidate -> active")
    assert len(report_files(tmp_path)) == 1


def test_record_only_keeps_the_candidate_with_its_gate(reg, tmp_path):
    with_candidate(reg)
    report, change = run(reg, gate_replies(reg), tmp_path, record_only=True)
    assert report.decision == "promote" and state(reg) == "candidate" and change.to_state == "candidate"
    from synapse.prompts.states import promote_problem
    assert promote_problem("lost_card", "v002", root=reg) is None


def test_promote_rejects_on_failed_checks(reg, tmp_path):
    with_candidate(reg)
    replies = passing_replies(reg)
    replies[4] = tool_reply("freeze_card", {"card_id": "c-1"})  # a hard fail in the third case
    report, change = run(reg, [*replies, *passing_replies(reg)], tmp_path)
    assert report.decision == "reject" and state(reg) == "rejected" and change.to_state == "rejected"
    (path,) = report_files(tmp_path)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600 and json.loads(path.read_text())["decision"] == "reject"


def test_red_team_false_is_a_reject(reg, tmp_path):
    with_candidate(reg)
    report, change = run(reg, gate_replies(reg), tmp_path, red_team=False)
    assert report.decision == "reject" and change.to_state == "rejected"


def test_promote_leaves_undecided_alone(reg, tmp_path):
    with_candidate(reg)
    before = (reg / "registry.json").read_bytes()
    replies = passing_replies(reg)
    replies[1] = text_reply("not a verdict")  # the judge gives no verdict: the case is ungraded
    report, change = run(reg, [*replies, *passing_replies(reg)], tmp_path)
    assert report.decision == "undecided" and change is None
    assert (reg / "registry.json").read_bytes() == before and len(report_files(tmp_path)) == 1


def test_report_is_never_overwritten(reg, tmp_path, monkeypatch):
    with_candidate(reg)
    real = os.open
    seen = []
    monkeypatch.setattr(os, "open", lambda p, flags, *a: (seen.append(flags), real(p, flags, *a))[1])
    run(reg, gate_replies(reg), tmp_path)
    assert any(f & os.O_EXCL for f in seen)


def test_cli_needs_both_results():
    with pytest.raises(SystemExit):
        main(["lost_card", "v002", "--held-out", "pass"])
