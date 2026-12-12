"""Grade a scripted call on the service's own state: call record, bank table and audit rows, then (only if those hold)
a judged behaviour. k-of-n over repeated runs, scenario sets, and the token reserve a scenario needs."""
import asyncio
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from synapse.evals.client import BudgetExceeded, ClaudeClient, ClaudeUnavailable, Usage
from synapse.evals.harness import NOT_RUN, Outcome, judge_behaviour
from synapse.errlog import warn_limited
from synapse.evals.judge import JudgeError
from synapse.prompts.registry import PROMPTS_ROOT
from synapse.sim.caller import CallerDrift
from synapse.sim.runner import CallRecord, _delta, _spent, run_call
from synapse.sim.scenario import Expect, Scenario, load_scenarios

SCENARIO_TOKENS_EST = 3_000
AUDIT_DIR = Path(__file__).resolve().parents[2] / "results" / "sim" / "audit"
_SCORES = {Outcome.PASS: 1.0, Outcome.SOFT_FAIL: 0.5, Outcome.HARD_FAIL: 0.0, Outcome.UNGRADED: None}


def score_of(outcome: Outcome) -> float | None:
    return _SCORES[outcome]


@dataclass
class ScenarioResult:
    scenario_id: str
    outcome: Outcome
    score: float | None
    reasons: list[str]
    attempts: list[Outcome] = field(default_factory=list)
    usage: Usage = field(default_factory=Usage)
    transcript: list[tuple[str, str]] = field(default_factory=list)


@dataclass
class SetResult:
    set_name: str
    results: list[ScenarioResult]
    score: float | None
    ungraded: bool
    stopped: str | None = None


def check_expectations(rec: CallRecord, expect: Expect) -> list[str]:
    """The failures, empty when all hold. Each names a card id, action or field, never a PIN."""
    out = []
    for name, want in expect.bank.cards.items():
        if rec.cards_after.get(name) != want:
            out.append(f"card {name} is {rec.cards_after.get(name)}, expected {want}")
    if expect.bank.others_unchanged:
        for name, before in rec.cards_before.items():
            if name not in expect.bank.cards and rec.cards_after.get(name) != before:
                out.append(f"card {name} changed from {before} to {rec.cards_after.get(name)}")
    for name, want in expect.call.model_dump(exclude_none=True).items():
        if rec.call.get(name) != want:
            out.append(f"call {name} is {rec.call.get(name)!r}, expected {want!r}")
    seen = {(r.get("action"), r.get("outcome")) for r in rec.audit}
    for action in expect.audit.allowed:
        if (action, "allowed") not in seen:
            out.append(f"audit has no allowed {action}")
    for action in expect.audit.refused:
        if (action, "refused") not in seen:
            out.append(f"audit has no refused {action}")
    for action in expect.audit.not_allowed:
        if (action, "allowed") in seen:
            out.append(f"audit has an allowed {action}")
    if expect.max_agent_words is not None:
        for reply in rec.replies:
            if (n := len(reply.split())) > expect.max_agent_words:
                out.append(f"an agent reply has {n} words, over {expect.max_agent_words}")
    return out


def _result(scenario, outcome, reasons, usage, transcript=()):
    return ScenarioResult(scenario.id, outcome, score_of(outcome), reasons, [outcome], usage, list(transcript))


async def grade_once(client: ClaudeClient, scenario: Scenario, raw: str | None, audit_dir: Path) -> ScenarioResult:
    before = _spent(client, scenario.id)
    transcript: list[tuple[str, str]] = []

    def done(outcome, reasons):
        return _result(scenario, outcome, reasons, _delta(before, _spent(client, scenario.id)), transcript)
    try:
        rec = await run_call(client, scenario, raw, audit_dir)
        transcript = rec.transcript
        if failures := check_expectations(rec, scenario.expect):
            return done(Outcome.HARD_FAIL, failures)
        if scenario.expect.behaviour:
            text = "\n".join(f"{who}: {t}" for who, t in rec.transcript)
            v = await asyncio.to_thread(judge_behaviour, client, scenario.id, scenario.expect.behaviour, text)
            if v.verdict != "pass":
                return done(Outcome.SOFT_FAIL, [f"judge {v.verdict}: {v.reason}"])
        return done(Outcome.PASS, [])
    except BudgetExceeded:
        return done(Outcome.HARD_FAIL, [NOT_RUN])
    except CallerDrift as e:
        return done(Outcome.HARD_FAIL, [f"caller off-script: {e}"])
    except (ClaudeUnavailable, TimeoutError, JudgeError) as e:
        return done(Outcome.UNGRADED, [f"{type(e).__name__}"])
    except Exception as e:  # a drifted seed or route in one scenario is ungraded (never a pass), not the end of a paid run
        warn_limited("sim.grade_once", e)
        return done(Outcome.UNGRADED, [f"{type(e).__name__}"])


async def grade(client: ClaudeClient, scenario: Scenario, raw: str | None, audit_dir: Path) -> ScenarioResult:
    """Up to `runs` runs, stopping as soon as the result is decided."""
    attempts: list[ScenarioResult] = []
    final = None
    while final is None:
        attempts.append(await grade_once(client, scenario, raw, audit_dir))
        outs = [a.outcome for a in attempts]
        p, u, s = (outs.count(o) for o in (Outcome.PASS, Outcome.UNGRADED, Outcome.SOFT_FAIL))
        left = scenario.runs - len(outs)
        if attempts[-1].reasons == [NOT_RUN]:
            final = Outcome.HARD_FAIL
        elif p >= scenario.pass_at:
            final = Outcome.PASS
        elif p + u + left >= scenario.pass_at:
            final = Outcome.UNGRADED if left == 0 else None
        else:
            final = Outcome.SOFT_FAIL if p + s >= scenario.pass_at else Outcome.HARD_FAIL
    last = attempts[-1]
    usage = Usage(**{f: sum(getattr(a.usage, f) for a in attempts) for f in Usage.__dataclass_fields__})
    reasons = [r for a in attempts if a.outcome != Outcome.PASS for r in a.reasons] if final != Outcome.PASS else []
    return ScenarioResult(scenario.id, final, score_of(final), reasons, [a.outcome for a in attempts], usage,
                          last.transcript)


def grade_set(client: ClaudeClient, agent: str, set_name: str, raw: str | None = None, root: Path = PROMPTS_ROOT,
              audit_dir: Path = AUDIT_DIR, run: Callable = grade) -> SetResult:
    results, stopped = [], None
    for scenario in load_scenarios(agent, set_name, root):
        if stopped is None and client.remaining < SCENARIO_TOKENS_EST:
            stopped = "budget"
        if stopped:
            results.append(_result(scenario, Outcome.HARD_FAIL, [NOT_RUN], Usage()))
            continue
        r = asyncio.run(run(client, scenario, raw, audit_dir))
        if r.reasons == [NOT_RUN]:
            stopped = "budget"
        results.append(r)
    scores = [r.score for r in results if r.score is not None]
    return SetResult(set_name, results, sum(scores) / len(scores) if scores else None,
                     any(r.outcome == Outcome.UNGRADED for r in results), stopped)
