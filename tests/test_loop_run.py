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
from synapse.prompts.states import Change, change_state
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


def good_gate(c, agent, candidate, *, held_out, red_team, root, **_):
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


def test_a_gate_pass_stops_at_candidate_with_lineage(root, tmp_path):
    report, subjects = go(root, tmp_path)
    assert report.decision == "candidate" and report.candidate == "v002"
    assert (state(root, "v002").state, state(root, "v001").state) == ("candidate", "active")
    assert state(root, "v002").gate["decision"] == "promote"
    assert {"held_out", "red_team", "held_out/h-a"} <= set(state(root, "v002").scores)
    v = state(root, "v002")
    assert (v.parent, v.optimizer, v.dataset_sha256) == ("v001", "fixed", R.dataset_sha256(AGENT, root))
    assert len(v.dataset_sha256) == 64 and v.cost_usd == report.cost_usd
    assert subjects == [] and (tmp_path / "results" / "run-A" / "report.json").stat().st_mode & 0o777 == 0o600


def test_the_loop_never_activates_whatever_the_scores(root, tmp_path):
    go(root, tmp_path, grade_set_fn=grader(lambda s, raw: {i: 1.0 for i in IDS[s]}), c=client(n=1))
    assert [v for v, e in load_registry(root, AGENT).agents[AGENT].versions.items() if e.state == "active"] == ["v001"]
    assert not [t for t in load_registry(root, AGENT).agents[AGENT].transitions if t.to_state == "active" and t.version != "v001"]


@pytest.mark.parametrize("agent", ["guardrail", "guard_x", "citation_lock"])
def test_denylisted_agents_are_refused_before_any_call(root, tmp_path, agent):
    c = client()
    with pytest.raises(ValueError, match="never edited"):
        R.loop_run(c, agent, FixedProposer(["x"]), root=root, audit_dir=tmp_path / "audit", results_dir=tmp_path / "results")
    assert c.requests == 0 and not (tmp_path / "results").exists()


def test_old_registry_without_lineage_fields_loads(root):
    v = state(root, "v001")
    assert (v.optimizer, v.optimizer_version, v.dataset_sha256, v.cost_usd) == (None, None, None, None)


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


def person_promotes(root, report):
    """What `python -m synapse.evals.promote` does, in the state the registry ends in."""
    gate = good_gate(client(), AGENT, report.candidate, held_out=True, red_team=True, root=root).model_dump()
    change_state(AGENT, report.candidate, "active", "a person promoted", gate=gate, root=root)


def watch_plan(score):
    return lambda s, raw: {"w-a": score, "w-b": score} if s == "watch" and NEW in raw else None


def run_watch(root, tmp_path, plan):
    report, _ = go(root, tmp_path)
    person_promotes(root, report)
    subjects = []
    verdict = R.watch(client(), AGENT, "v002", "v001", root, grade_set_fn=grader(plan), audit_dir=tmp_path / "audit",
                      commit=lambda ch: subjects.append(ch.message))
    return verdict, subjects


def test_worse_version_is_rolled_back_by_the_watch_after_a_person_promoted(root, tmp_path):
    verdict, subjects = run_watch(root, tmp_path, watch_plan(0.0))
    assert verdict[0] == "rolled_back"
    assert (state(root, "v001").state, state(root, "v002").state) == ("active", "rejected")
    reasons = [t.reason for t in load_registry(root, AGENT).agents[AGENT].transitions if t.version == "v002"]
    assert "watch" in reasons[-1] and "w-a" in reasons[-1] and len(subjects) == 1 and "rollback" in subjects[0]


def test_watch_within_drop_keeps_the_version(root, tmp_path):
    verdict, _ = run_watch(root, tmp_path, lambda s, raw: {"w-a": 0.7, "w-b": 1.0} if s == "watch" and NEW in raw else None)
    assert verdict[0] == "kept" and state(root, "v002").state == "active"
    assert state(root, "v002").scores["watch"] == pytest.approx(0.85)


def test_watch_outage_is_not_a_rollback(root, tmp_path):
    verdict, _ = run_watch(root, tmp_path, lambda s, raw: {"w-a": None, "w-b": 1.0} if s == "watch" and NEW in raw else None)
    assert verdict[0] == "ungraded" and state(root, "v002").state == "active" and "watch" not in state(root, "v002").scores


def test_budget_stop_leaves_a_valid_registry(root, tmp_path):
    def plan(s, raw):
        if s == "held_out" and NEW in raw:
            raise BudgetExceeded("out")
    report, _ = go(root, tmp_path, grade_set_fn=grader(plan))
    assert report.stopped == "budget"
    entry = load_registry(root, AGENT).agents[AGENT]
    assert [v for v in entry.versions.values() if v.state == "active"].__len__() == 1


def test_a_timeout_after_the_candidate_is_registered_rejects_it_and_still_writes_the_report(root, tmp_path):
    def plan(s, raw):
        if s == "held_out" and NEW in raw:
            raise R.LoopTimeout
    report, subjects = go(root, tmp_path, grade_set_fn=grader(plan))
    assert report.stopped == "timeout" and (tmp_path / "results" / "run-A" / "report.json").exists()
    assert state(root, "v002").state == "rejected" and "not gated" in report.reasons[0]
    assert len(subjects) == 2


def test_a_reject_commits_the_candidate_before_the_registry_change(root, tmp_path):
    def reject(c, agent, candidate, *, held_out, red_team, root, **_):
        return good_gate(c, agent, candidate, held_out=False, red_team=red_team, root=root)
    subjects = []
    R.loop_run(client(), AGENT, FixedProposer([read_raw(AGENT, "v001", root) + NEW]), root=root, run_id="run-B",
               commit=lambda ch: subjects.append((ch.message, [f.name for f in ch.files])), audit_dir=tmp_path / "audit",
               results_dir=tmp_path / "results", grade_set_fn=grader(), gate_fn=reject)
    assert len(subjects) == 2 and "v002.md" in subjects[0][1] and "rejected" in subjects[1][0]


class Starved(FixedProposer):
    stopped = "budget"
    clients = (ClaudeClient(1000, sdk=FakeSDK([])),)


def test_a_starved_reflection_is_reported_and_its_tokens_counted(root, tmp_path):
    p = Starved([read_raw(AGENT, "v001", root) + NEW])
    p.clients[0].record("r", 400, 100)
    report, _ = go(root, tmp_path, proposer=p)
    assert report.stopped == "budget" and report.tokens_used >= 500


def test_the_reflector_and_the_subject_share_one_budget(root, tmp_path, monkeypatch):
    seen = {}
    monkeypatch.setattr(cli, "_client", lambda agent, budget: seen.setdefault("subject", budget) and client())
    monkeypatch.setattr(cli, "ClaudeClient", lambda budget, **kw: seen.setdefault("reflector", budget) and client())
    monkeypatch.setattr(cli, "RESULTS", tmp_path / "results")
    monkeypatch.setattr(cli, "loop_run", lambda *a, **k: R.LoopReport("run-X", AGENT, "v001", None, "no_candidate", {}, 0, None, [], []))
    assert cli.main(["run", "--agent", AGENT, "--root", str(root), "--budget", "9000"]) == 0
    assert seen["subject"] + seen["reflector"] == 9000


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
    go(root, tmp_path, FixedProposer([read_raw(AGENT, "v001", root) + "\nMore."]), run_id="run-B", c=client(n=2))
    v2, v3 = state(root, "v002"), state(root, "v003")
    assert (v2.parent, v2.run, v3.parent, v3.run) == ("v001", "run-A", "v001", "run-B")
    assert "held_out" in v3.scores and v3.state == "candidate"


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
    monkeypatch.setattr(cli, "_client", lambda agent, budget: client())
    monkeypatch.setattr(cli, "ClaudeClient", lambda budget, **kw: client())
    monkeypatch.setattr(cli, "RESULTS", tmp_path / "results")
    out = {"stopped": None}
    monkeypatch.setattr(cli, "loop_run", lambda *a, **k: R.LoopReport("run-X", AGENT, "v001", None, "no_candidate", {}, 0,
                                                                      out["stopped"], [], []))
    argv = ["run", "--agent", AGENT, "--root", str(root)]
    assert cli.main(argv) == 0
    printed = capsys.readouterr().out
    assert "no_candidate" in printed and "run-X" in printed
    out["stopped"] = "budget"
    assert cli.main(argv) == 2
    out["stopped"] = None
    monkeypatch.setattr(cli.signal, "alarm", lambda n: n and signal.raise_signal(signal.SIGALRM))
    assert cli.main(argv) == 3


def test_cli_watch_refuses_without_a_replaced_version_to_compare(root, monkeypatch, capsys):
    monkeypatch.setattr(cli, "_client", lambda agent, budget: client())
    assert cli.main(["watch", "--agent", AGENT, "--root", str(root)]) == 2
    assert "no replaced version" in capsys.readouterr().err


def test_cli_propose_runs_under_the_timeout(root, tmp_path, monkeypatch):
    findings = tmp_path / "f.txt"
    findings.write_text("a finding\n")
    monkeypatch.setattr(cli, "build_studio", lambda env: None)
    monkeypatch.setattr(cli.studio_agent, "run", lambda *a, **k: signal.raise_signal(signal.SIGALRM))
    assert cli.main(["propose", "--agent", AGENT, "--findings", str(findings)]) == 3


def test_cli_refuses_a_judge_that_is_the_subject(root, monkeypatch, capsys):
    """A file with one entry: the judge would grade itself, so the run is refused, not run (the shipped file has claude-judge)."""
    from synapse.providers import config as C
    monkeypatch.setattr(cli, "load_config", lambda: C.ProvidersConfig(
        default="a", providers={"a": C.ProviderEntry(kind="anthropic-login", model="m1")}))
    assert cli.main(["run", "--agent", AGENT, "--root", str(root)]) == 2
    assert "would grade itself" in capsys.readouterr().err


def test_two_runs_started_in_the_same_second_get_their_own_ids():
    from synapse.loop.replay import new_replay_id
    from synapse.loop.run import new_run_id
    assert len({new_run_id() for _ in range(50)}) == 50 and len({new_replay_id() for _ in range(50)}) == 50
