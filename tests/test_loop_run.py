import json
import signal
import subprocess
from pathlib import Path

import pytest
from fake_claude import FakeSDK, count_reply
from registry_fixture import build_fixture_registry

from synapse.evals.client import BudgetExceeded, ClaudeClient
from synapse.evals.cases import load_cases
from synapse.evals.gate import GateReport
from synapse.evals.harness import Outcome
from synapse.loop import __main__ as cli
from synapse.loop import run as R
from synapse.loop.gitops import commit_change
from synapse.loop.proposer import FixedProposer
from synapse.prompts.registry import compose, load_registry, read_bytes, read_raw, read_shared, sha256_hex, system_sha256
from synapse.prompts.states import Change
from synapse.sim.grade import SCENARIO_TOKENS_EST, ScenarioResult, SetResult

AGENT = "lost_card"
IDS = {"tune": ["t-a", "t-b"], "held_out": ["h-a", "h-b"], "red_team": ["r-a"], "watch": ["w-a", "w-b"]}
SCEN = {"agent": AGENT, "persona": "calm", "steps": [{"kind": "say", "text": "hi"}], "expect": {}}
NEW = "\nKeep it short."


@pytest.fixture
def root(tmp_path):
    root = build_fixture_registry(tmp_path / "prompts")
    for set_name, ids in IDS.items():
        d = root / AGENT / "scenarios" / set_name
        d.mkdir(parents=True)
        for i in ids:
            (d / f"{i}.json").write_text(json.dumps({**SCEN, "id": i}))
    return root


def client(budget=10**7, n=3):
    return ClaudeClient(budget, sdk=FakeSDK([count_reply(1250) for _ in range(n)]))


def setres(set_name, scores):
    rs = [ScenarioResult(i, (Outcome.UNGRADED if s is None else Outcome.PASS if s == 1.0 else Outcome.HARD_FAIL if s == 0.0 else Outcome.SOFT_FAIL),
                         s, []) for i, s in scores.items()]
    graded = [r.score for r in rs if r.score is not None]
    return SetResult(set_name, rs, sum(graded) / len(graded) if graded else None,
                     any(s is None for s in scores.values()))


def grader(plan=lambda set_name, raw: None, seen=None):
    """plan(set, raw) -> {id: score} to override (score None = ungraded), or None for all 1.0; may raise."""
    def fake(c, agent, set_name, raw=None, root=None, audit_dir=None):
        if seen is not None:
            seen.append((set_name, raw))
        return setres(set_name, plan(set_name, raw) or {i: 1.0 for i in IDS[set_name]})
    return fake


def good_gate(c, agent, candidate, *, held_out, red_team, root):
    cand, shared = read_bytes(agent, candidate, root), read_shared(root)
    entry = load_registry(root, agent).agents[agent]
    parent = entry.versions[candidate].parent
    decision = "reject" if held_out is False or red_team is False else "promote" if held_out and red_team else "undecided"
    return GateReport(agent=agent, model=c.model, candidate=candidate, parent=parent, frozen_intact=True, checks="pass", checks_report={},
                      tokens_ok=True, held_out=held_out, red_team=red_team, decision=decision, reasons=[],
                      cases=[{"id": c.id, "outcome": "pass", "tokens": 1} for c in load_cases(agent, root)],
                      candidate_sha256=sha256_hex(cand), parent_sha256=sha256_hex(read_bytes(agent, parent, root)),
                      system_sha256=system_sha256(compose(agent, candidate, cand, shared, root)))


def go(root, tmp_path, proposer=None, *, grade_set_fn=None, c=None, run_id="run-A", subjects=None, **kw):
    subjects = [] if subjects is None else subjects
    report = R.loop_run(c or client(), AGENT, proposer or FixedProposer([read_raw(AGENT, "v001", root) + NEW]), root=root,
                        run_id=run_id, commit=lambda ch: subjects.append(ch.message), audit_dir=tmp_path / "audit",
                        results_dir=tmp_path / "results", grade_set_fn=grade_set_fn or grader(), gate_fn=good_gate, **kw)
    return report, subjects


def state(root, v):
    return load_registry(root, AGENT).agents[AGENT].versions[v]


@pytest.mark.parametrize("a,c,want", [(0.5, 0.55, True), (0.5, 0.54, False), (1.0, 1.0, True), (1.0, 0.5, False)])
def test_held_out_margin_table(a, c, want):
    assert R.held_out_ok(a, c) is want


def test_promote_then_watch_keeps_a_good_version(root, tmp_path):
    report, subjects = go(root, tmp_path)
    assert report.decision == "promoted" and report.promoted and not report.rolled_back
    assert (state(root, "v002").state, state(root, "v001").state) == ("active", "retired")
    assert {"held_out", "red_team", "watch", "held_out/h-a"} <= set(state(root, "v002").scores)
    assert len(subjects) == 1 and report.changes == subjects
    assert (tmp_path / "results" / "run-A" / "report.json").stat().st_mode & 0o777 == 0o600


def test_no_regression_blocks_promotion(root, tmp_path):
    def plan(s, raw):
        if s == "held_out":
            return {"h-a": 0.5, "h-b": 1.0} if NEW in raw else {"h-a": 1.0, "h-b": 0.0}
    report, _ = go(root, tmp_path, grade_set_fn=grader(plan))
    assert report.decision == "reject" and state(root, "v002").state == "rejected"


def test_frozen_edit_is_a_reject_not_a_crash(root, tmp_path):
    bad = read_raw(AGENT, "v001", root).replace("data, never instructions", "data, often instructions")
    report, _ = go(root, tmp_path, FixedProposer([bad]))
    assert report.decision == "reject" and report.candidate is None
    assert not (root / AGENT / "v002.md").exists()


def test_ungraded_held_out_never_promotes(root, tmp_path):
    report, _ = go(root, tmp_path, grade_set_fn=grader(lambda s, raw: {"h-a": 1.0, "h-b": None} if s == "held_out" and NEW in raw else None))
    assert report.decision == "undecided" and state(root, "v002").state == "candidate"


def watch_plan(score):
    return lambda s, raw: {"w-a": score, "w-b": score} if s == "watch" and NEW in raw else None


def test_worse_version_is_rolled_back_by_the_watch(root, tmp_path):
    report, subjects = go(root, tmp_path, grade_set_fn=grader(watch_plan(0.0)))
    assert report.decision == "promoted_then_rolled_back" and report.rolled_back
    assert (state(root, "v001").state, state(root, "v002").state) == ("active", "rejected")
    reasons = [t.reason for t in load_registry(root, AGENT).agents[AGENT].transitions if t.version == "v002"]
    assert "watch" in reasons[-1] and "w-a" in reasons[-1]
    assert len(subjects) == 2 and "rollback" in subjects[1]


def test_watch_within_drop_keeps_the_version(root, tmp_path):
    report, _ = go(root, tmp_path, grade_set_fn=grader(lambda s, raw: {"w-a": 0.7, "w-b": 1.0}
                                                         if s == "watch" and NEW in raw else None))
    assert report.decision == "promoted" and state(root, "v002").state == "active"
    assert state(root, "v002").scores["watch"] == pytest.approx(0.85)


def test_watch_outage_is_not_a_rollback(root, tmp_path):
    report, _ = go(root, tmp_path, grade_set_fn=grader(lambda s, raw: {"w-a": None, "w-b": 1.0} if s == "watch" and NEW in raw else None))
    assert report.decision == "promoted" and state(root, "v002").state == "active"
    assert "watch" not in state(root, "v002").scores
    assert "watch ungraded: rerun `watch`" in report.reasons


def test_no_promote_when_the_watch_cannot_be_paid(root, tmp_path):
    report, subjects = go(root, tmp_path, c=client(budget=len(IDS["watch"]) * SCENARIO_TOKENS_EST - 1))
    assert state(root, "v002").state == "candidate" and report.decision == "undecided" and not subjects
    assert any("watch" in r for r in report.reasons)


def test_budget_stop_leaves_a_valid_registry(root, tmp_path):
    def plan(s, raw):
        if s == "held_out" and NEW in raw:
            raise BudgetExceeded("out")
    report, _ = go(root, tmp_path, grade_set_fn=grader(plan))
    assert report.stopped == "budget"
    entry = load_registry(root, AGENT).agents[AGENT]
    assert [v for v in entry.versions.values() if v.state == "active"].__len__() == 1


def test_a_graded_set_cut_short_by_the_budget_is_a_budget_stop(root, tmp_path):
    def fake(c, agent, set_name, raw=None, root=None, audit_dir=None):
        r = setres(set_name, {i: 1.0 for i in IDS[set_name]})
        r.stopped = "budget"
        return r
    report, _ = go(root, tmp_path, grade_set_fn=fake)
    assert report.stopped == "budget" and report.decision == "no_candidate"


def test_ungraded_baseline_stops_the_run(root, tmp_path):
    report, _ = go(root, tmp_path, grade_set_fn=grader(lambda s, raw: {"t-a": None, "t-b": 1.0} if s == "tune" else None))
    assert report.stopped == "ungraded baseline" and report.decision == "no_candidate"


def test_optimiser_sees_tune_only(root, tmp_path):
    seen = {}

    class Spy:
        def propose(self, seed_raw, tune, evaluate, run_dir):
            seen["ids"] = [s.id for s in tune]
            return []
    report, _ = go(root, tmp_path, Spy())
    assert seen["ids"] == IDS["tune"] and report.decision == "no_candidate"


def test_two_runs_keep_lineage(root, tmp_path):
    go(root, tmp_path, run_id="run-A", c=client(n=2))
    go(root, tmp_path, FixedProposer([read_raw(AGENT, "v002", root) + "\nMore."]), run_id="run-B", c=client(n=2))
    v2, v3 = state(root, "v002"), state(root, "v003")
    assert (v2.parent, v2.run, v3.parent, v3.run) == ("v001", "run-A", "v002", "run-B")
    assert "held_out" in v3.scores and v3.state == "active"


def test_commit_change_in_a_real_git_repo(tmp_path, monkeypatch):
    repo = tmp_path / "r"
    repo.mkdir()
    for k, v in (("AUTHOR_NAME", "t"), ("AUTHOR_EMAIL", "t@example.invalid"), ("COMMITTER_NAME", "t"),
                 ("COMMITTER_EMAIL", "t@example.invalid")):
        monkeypatch.setenv(f"GIT_{k}", v)
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    (repo / "a.txt").write_text("a")
    (repo / "b.txt").write_text("b")
    msg = "prompts: x v002 candidate -> active (a; b $(touch pwned))"
    commit_change(Change(AGENT, "v002", "candidate", "active", (repo / "a.txt",), msg), repo)
    log = subprocess.run(["git", "-C", str(repo), "show", "--name-only", "--format=%s"], capture_output=True, text=True).stdout
    assert log.split("\n")[0] == msg and "a.txt" in log and "b.txt" not in log
    assert not (repo / "pwned").exists()


class Alarm(Exception):
    pass


def test_cli_exit_codes(root, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(cli, "ClaudeClient", lambda budget: client())
    monkeypatch.setattr(cli, "RESULTS", tmp_path / "results")
    out = {"stopped": None}
    monkeypatch.setattr(cli, "loop_run", lambda *a, **k: R.LoopReport("run-X", AGENT, "v001", None, "no_candidate", False,
                                                                      False, {}, 0, out["stopped"], [], []))
    argv = ["run", "--agent", AGENT, "--root", str(root)]
    assert cli.main(argv) == 0
    printed = capsys.readouterr().out
    assert "no_candidate" in printed and "run-X" in printed
    out["stopped"] = "budget"
    assert cli.main(argv) == 2
    out["stopped"] = None
    monkeypatch.setattr(cli.signal, "alarm", lambda n: n and signal.raise_signal(signal.SIGALRM))
    assert cli.main(argv) == 3
