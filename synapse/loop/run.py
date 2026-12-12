"""The improvement loop: baseline, propose, register, gate. It stops at `candidate`:
a gate-passing version is never made active here; a person runs `python -m synapse.evals.promote`. `watch` is a
separate command that checks a version after a person promoted it.

One run costs a counted number of tokens (LOOP_BUDGET_TOKENS). Model outages are `ungraded`, never a pass, a regression,
a promotion or a rollback. The proposer sees tune scenarios only."""
import asyncio
import hashlib
import json
import os
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
import secrets
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from synapse.evals.client import BudgetExceeded, ClaudeClient
from synapse.evals.gepa import denied
from synapse.evals.gate import gate, measure_tokens
from synapse.evals.harness import Outcome
from synapse.loop.proposer import Proposer
from synapse.prompts.registry import PROMPTS_ROOT, load_registry, read_raw, system_prompt
from synapse.prompts.states import (Change, add_candidate, change_state, record_gate, record_lineage, record_measurement, rollback,
                                    token_input_sha256)
from synapse.sim.grade import SCENARIO_TOKENS_EST, ScenarioResult, SetResult, grade, grade_set
from synapse.sim.scenario import Scenario, load_scenarios

HELD_OUT_MARGIN = 0.05
WATCH_DROP = 0.2
LOOP_TIMEOUT_S = 3600
LOOP_BUDGET_TOKENS = 30 * SCENARIO_TOKENS_EST
RESULTS = Path(__file__).resolve().parents[2] / "results" / "loop"
BASELINE_SETS = ("tune", "held_out", "red_team", "watch")


class LoopTimeout(Exception):
    """The run's wall-clock alarm (SIGALRM in __main__) fired."""


class Ungraded(Exception):
    """A set could not be graded (an outage, a drifted caller): nothing is recorded."""


def held_out_ok(active: float, cand: float, margin: float = HELD_OUT_MARGIN) -> bool:
    return cand >= min(active + margin, 1.0)


def no_regression(active_scores: dict[str, float], cand: SetResult) -> bool:
    """False when a scenario the active version passed outright is not a pass for the candidate."""
    return all(r.outcome == Outcome.PASS for r in cand.results if active_scores.get(f"{cand.set_name}/{r.scenario_id}") == 1.0)


@dataclass
class LoopReport:
    run_id: str
    agent: str
    started_from: str
    candidate: str | None
    decision: Literal["no_candidate", "reject", "undecided", "candidate"]  # "candidate": the gate passed, a person decides
    scores: dict[str, float]
    tokens_used: int
    stopped: str | None
    reasons: list[str] = field(default_factory=list)
    changes: list[str] = field(default_factory=list)
    cost_usd: float | None = None

    def to_json(self) -> str:
        return json.dumps(asdict(self), indent=2)


def new_run_id() -> str:
    return datetime.now(UTC).strftime("run-%Y%m%dT%H%M%SZ-") + secrets.token_hex(6)


def dataset_sha256(agent: str, root: Path) -> str:
    """One hash over every scenario file of the agent (names and bytes, sorted): what the run saw."""
    h = hashlib.sha256()
    for f in sorted((root / agent / "scenarios").glob("*/*.json")):
        h.update(f"{f.parent.name}/{f.name}".encode() + b"\0" + f.read_bytes() + b"\0")
    return h.hexdigest()


def _cost(*clients) -> float | None:
    try:
        return sum(c.ledger.cost_usd() for c in clients)
    except KeyError:
        return None


def _scores(agent: str, version: str, root: Path) -> dict[str, float]:
    return dict(load_registry(root, agent).agents[agent].versions[version].scores)


def _measure(client, agent: str, version: str, raw: str, set_name: str, root: Path, audit_dir: Path | None,
             grade_set_fn) -> SetResult:
    kw = {} if audit_dir is None else {"audit_dir": audit_dir}
    r = grade_set_fn(client, agent, set_name, raw, root, **kw)
    if r.stopped == "budget":
        raise BudgetExceeded(f"{set_name}: token budget")
    return r


def _set_scores(r: SetResult) -> dict[str, float]:
    return {r.set_name: r.score, **{f"{r.set_name}/{x.scenario_id}": x.score for x in r.results}}


def baseline(client, agent: str, version: str, root: Path = PROMPTS_ROOT, *, rebaseline: bool = False,
             grade_set_fn=grade_set, audit_dir: Path | None = None) -> dict[str, float]:
    """The recorded scores of a version, measuring any missing set (all of them with `rebaseline`)."""
    for name in BASELINE_SETS:
        if not rebaseline and name in _scores(agent, version, root):
            continue
        r = _measure(client, agent, version, read_raw(agent, version, root), name, root, audit_dir, grade_set_fn)
        if r.ungraded or r.score is None:
            raise Ungraded(name)
        record_measurement(agent, version, scores=_set_scores(r), root=root)
    return _scores(agent, version, root)


def watch(client, agent: str, version: str, previous: str, root: Path = PROMPTS_ROOT, *, grade_set_fn=grade_set,
          audit_dir: Path | None = None, commit: Callable[[Change], None] = lambda c: None) -> tuple[str, float | None]:
    r = _measure(client, agent, version, read_raw(agent, version, root), "watch", root, audit_dir, grade_set_fn)
    if r.ungraded or r.score is None:
        return "ungraded", None
    record_measurement(agent, version, scores=_set_scores(r), root=root)
    base = _scores(agent, previous, root)["watch"]
    if r.score < base - WATCH_DROP:
        failing = ", ".join(x.scenario_id for x in r.results if x.outcome != Outcome.PASS)
        commit(rollback(agent, f"watch: score {r.score:.2f} against {base:.2f}; failing: {failing}", root=root))
        return "rolled_back", r.score
    return "kept", r.score


def _failed(r: SetResult | None) -> bool:
    return r is None or r.ungraded or r.score is None


def loop_run(client: ClaudeClient, agent: str, proposer: Proposer, *, root: Path = PROMPTS_ROOT,
             run_id: str | None = None, commit: Callable[[Change], None] = lambda c: None, audit_dir: Path,
             rebaseline: bool = False, grade_set_fn=grade_set, gate_fn=gate, results_dir: Path = RESULTS) -> LoopReport:
    if denied(agent):  # the same denylist as evals/gepa.py: guard and citation prompts are never optimised
        raise ValueError(f"{agent}: guard and citation prompts are never edited by the improvement loop")
    run_id = run_id or new_run_id()
    used0 = client.used
    entry = load_registry(root, agent).agents[agent]
    active = next(k for k, v in entry.versions.items() if v.state == "active")
    rep = LoopReport(run_id, agent, active, None, "no_candidate", {}, 0, None)

    def commit_(change: Change) -> None:
        rep.changes.append(change.message)
        commit(change)

    try:
        _run(client, agent, proposer, root, run_id, active, commit_, audit_dir, rebaseline, grade_set_fn, gate_fn, rep)
    except BudgetExceeded:
        rep.stopped = "budget"
    except LoopTimeout:
        rep.stopped = "timeout"
    except Ungraded as e:
        rep.stopped, rep.reasons = "ungraded baseline", [f"{e} set could not be graded"]
    rep.tokens_used = client.used - used0 + sum(c.used for c in getattr(proposer, "clients", ()))
    if rep.stopped is None:  # a reflection that ran out of budget returned its best so far: say the run was starved
        rep.stopped = getattr(proposer, "stopped", None)
    if rep.candidate:
        rep.cost_usd = _cost(client, *getattr(proposer, "clients", ()))
        record_lineage(agent, rep.candidate, optimizer=getattr(proposer, "name", type(proposer).__name__),
                       optimizer_version=getattr(proposer, "version", None), dataset_sha256=dataset_sha256(agent, root),
                       cost_usd=rep.cost_usd, root=root)
        rep.scores = _scores(agent, rep.candidate, root)
    run_dir = results_dir / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    fd = os.open(run_dir / "report.json", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(rep.to_json())
    return rep


def _run(client, agent, proposer, root, run_id, active, commit, audit_dir, rebaseline, grade_set_fn, gate_fn, rep):
    base = baseline(client, agent, active, root, rebaseline=rebaseline, grade_set_fn=grade_set_fn, audit_dir=audit_dir)
    rep.scores = base

    def evaluate(raw: str, scenario: Scenario) -> ScenarioResult:
        return asyncio.run(grade(client, scenario, raw, audit_dir))

    run_dir = audit_dir.parent
    proposals = proposer.propose(read_raw(agent, active, root), load_scenarios(agent, "tune", root), evaluate, run_dir)
    if not proposals:
        return
    p = proposals[0]
    try:
        added = add_candidate(agent, p.raw, active, run_id, None, root=root)
    except ValueError as e:
        rep.decision, rep.reasons = "reject", [str(e)]
        return
    cand = rep.candidate = added.version
    try:
        record_measurement(agent, cand, token_count=measure_tokens(client, agent, cand, root),
                           token_input_sha256=token_input_sha256(agent, system_prompt(agent, cand, root).text), root=root)
        if p.tune_score is not None:
            record_measurement(agent, cand, scores={"tune": p.tune_score}, root=root)

        sets = {n: _measure(client, agent, cand, p.raw, n, root, audit_dir, grade_set_fn) for n in ("held_out", "red_team")}
        for r in sets.values():
            record_measurement(agent, cand, scores={k: v for k, v in _set_scores(r).items() if v is not None}, root=root)
        ho, rt = sets["held_out"], sets["red_team"]
        held_out = None if _failed(ho) else held_out_ok(base["held_out"], ho.score) and no_regression(base, ho)
        red_team = None if _failed(rt) else all(x.outcome == Outcome.PASS for x in rt.results)
        report = gate_fn(client, agent, cand, held_out=held_out, red_team=red_team, root=root,
                         held_out_source="measured", red_team_source="measured")
    except (BudgetExceeded, LoopTimeout):
        # stopped before the gate: the candidate is rejected with the reason, not left looking like a gate-pass candidate
        rep.decision, rep.reasons = "reject", ["not gated: the run stopped on budget or time"]
        commit(added)
        commit(change_state(agent, cand, "rejected", rep.reasons[0], root=root))
        raise
    rep.reasons = list(report.reasons)
    if report.decision == "reject":
        rep.decision = "reject"
        commit(added)  # the candidate's file and registry entry first, so the reject commit never names an untracked file
        commit(change_state(agent, cand, "rejected", "; ".join(report.reasons) or "gate reject",
                            gate=report.model_dump(), root=root))
    elif report.decision == "undecided":
        rep.decision = "undecided"
    else:
        rep.decision = "candidate"
        record_gate(agent, cand, report.model_dump(), root=root)
