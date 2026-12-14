"""Offline GEPA-style prompt improvement: reflect on failed prompt checks, propose a rewrite, score it
on the same checks, keep the Pareto front, and write the best as a PROPOSED version (state candidate) via add_candidate.

It never activates, promotes or rejects: promotion stays with `python -m synapse.evals.promote` and a person. Frozen
sections are refused by frozen_intact here and again by add_candidate. Guard prompts are on a denylist.
Live use (the CLI) is owner-gated and spends against a USD budget per run and the dev_cloud ledger budget; tests use fakes only."""
import argparse
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Protocol

from synapse.evals.cases import load_cases
from synapse.evals.client import BudgetExceeded, ClaudeClient
from synapse.evals.harness import Outcome, run_cases
from synapse.guard import PREAMBLE, quote_untrusted
from synapse.prompts.registry import PROMPTS_ROOT, Prompt, active_version, check_names, load_registry, read_raw, read_shared
from synapse.prompts.render import frozen_intact, render
from synapse.prompts.states import MAX_RAW_BYTES, Change, add_candidate

DENY_AGENTS = frozenset({"guardrail"})
_DENY_PATTERN = re.compile(r"guard|citation")
PROPOSE_MAX_TOKENS = 4096


@dataclass(frozen=True)
class CaseScore:
    case_id: str
    score: float  # 1.0 pass, 0.0 fail
    reason: str = ""


class Proposer(Protocol):
    def propose(self, parent_raw: str, failures: list[CaseScore]) -> str: ...  # the full new version file


Scorer = Callable[[str], list[CaseScore]]


@dataclass
class Result:
    agent: str
    parent: str
    parent_mean: float
    best_mean: float
    stopped: str | None  # "budget", "no failures", or None when the rounds ran out
    spent_usd: float
    rejected: int  # proposals dropped before scoring (frozen change, too big, duplicate)
    change: Change | None  # the proposed candidate; None when nothing beat the parent


def denied(agent: str) -> bool:
    return agent in DENY_AGENTS or bool(_DENY_PATTERN.search(agent))


def _mean(s: list[CaseScore]) -> float:
    return sum(c.score for c in s) / len(s) if s else 0.0


def _dominates(a: list[CaseScore], b: list[CaseScore]) -> bool:
    return all(x.score >= y.score for x, y in zip(a, b)) and any(x.score > y.score for x, y in zip(a, b))


def optimise(agent: str, proposer: Proposer, scorer: Scorer, spent_usd: Callable[[], float], *, budget_usd: float,
             rounds: int, run_id: str, root: Path = PROMPTS_ROOT) -> Result:
    check_names(agent)
    if denied(agent):
        raise ValueError(f"{agent}: guard and citation prompts are never edited by the optimizer")
    if not budget_usd > 0:  # the lifetime dev_cloud budget caps what a run can really spend (usage_store)
        raise ValueError(f"budget must be above 0 USD, got {budget_usd}")
    entry = load_registry(root, agent).agents[agent]
    parent = active_version(agent, entry)
    parent_raw = read_raw(agent, parent, root)
    step = 0.0  # the dearest step so far: the next one is allowed only if it fits under the budget after it

    def spent() -> float:
        try:
            return spent_usd()
        except KeyError:
            return float("inf")  # an unpriced model is not free

    def room() -> bool:
        return spent() + step <= budget_usd

    def run(fn, *a):
        nonlocal step
        before = spent()
        out = fn(*a)
        step = max(step, spent() - before)
        return out

    if spent() >= budget_usd:
        raise ValueError("budget already spent")
    base = run(scorer, parent_raw)
    pool: list[tuple[str, list[CaseScore]]] = [(parent_raw, base)]
    seen, rejected, stopped = {parent_raw}, 0, None
    for _ in range(rounds):
        if not room():
            stopped = "budget"
            break
        src_raw, src_scores = max(pool, key=lambda p: _mean(p[1]))  # the best member: a rewrite of the worst is paid for and then thrown away
        failures = [c for c in src_scores if c.score < 1.0]
        if not failures:
            stopped = "no failures"
            break
        try:
            cand = run(proposer.propose, src_raw, failures)
        except BudgetExceeded:  # the token budget ran out mid-proposal: keep the pool and what it cost
            stopped = "budget"
            break
        if (not cand.strip() or cand in seen or len(cand.encode()) > MAX_RAW_BYTES or not _frozen_ok(cand, parent_raw)):
            rejected += 1
            continue
        seen.add(cand)
        if not room():
            stopped = "budget"
            break
        try:
            scores = run(scorer, cand)
        except BudgetExceeded:
            stopped = "budget"
            break
        if len(scores) != len(base):
            rejected += 1
            continue
        pool = [p for p in pool if not _dominates(scores, p[1])]
        if not any(_dominates(p[1], scores) for p in pool):
            pool.append((cand, scores))
    best_raw, best_scores = max(pool, key=lambda p: (_mean(p[1]), -len(p[0])))  # best mean, then shortest
    change = None
    if _mean(best_scores) > _mean(base):
        change = add_candidate(agent, best_raw, parent, run_id, None, root=root)
    return Result(agent, parent, _mean(base), _mean(best_scores), stopped, spent(), rejected, change)


def _frozen_ok(raw: str, parent_raw: str) -> bool:
    try:
        return frozen_intact(raw, parent_raw)
    except ValueError:
        return False


def harness_scorer(client: ClaudeClient, agent: str, root: Path = PROMPTS_ROOT) -> Scorer:
    """Score a version file on the agent's own prompt checks with the existing harness."""
    cases, shared = load_cases(agent, root), render(read_shared(root).decode("utf-8"))

    def score(raw: str) -> list[CaseScore]:
        report = run_cases(client, agent, Prompt(agent, "candidate", shared + "\n\n" + render(raw)), cases)
        return [CaseScore(r.case_id, 1.0 if r.outcome == Outcome.PASS else 0.0, "; ".join(r.reasons)) for r in report.results]
    return score


class ClaudeProposer:
    """Reflection: show the model the prompt and what failed, get a full rewrite back."""

    def __init__(self, client: ClaudeClient):
        self.client = client

    def propose(self, parent_raw: str, failures: list[CaseScore]) -> str:
        why = quote_untrusted("\n".join(f"- {c.case_id}: {c.reason or 'failed'}" for c in failures), "tool_result")  # the judge's words
        r = self.client.create("gepa.propose", max_tokens=PROPOSE_MAX_TOKENS, system=(
            "Improve this voice-agent prompt so the failed checks pass. Reply with the complete new file only. Keep every "
            f"line between <!-- frozen --> and <!-- /frozen --> markers, and the marker lines, exactly as they are.\n\n{PREAMBLE}"),
            messages=[{"role": "user", "content": f"Failed checks:\n{why}\n\nPrompt file:\n{parent_raw}"}])
        if getattr(r, "stop_reason", None) == "max_tokens":
            return ""  # cut off: the optimiser counts an empty proposal as rejected
        text = "".join(b.text for b in r.content if getattr(b, "type", None) == "text")
        if m := re.fullmatch(r"\s*```[\w-]*\n(.*?)\n```\s*", text, re.S):  # one surrounding code fence
            return m.group(1) + "\n"
        return text


def main(argv: list[str]) -> int:
    p = argparse.ArgumentParser(prog="python -m synapse.evals.gepa")
    p.add_argument("agent")
    p.add_argument("--budget-usd", type=float, required=True)
    p.add_argument("--rounds", type=int, default=4)
    p.add_argument("--run-id", required=True)
    p.add_argument("--max-tokens", type=int, default=400_000)
    p.add_argument("--live", action="store_true", help="confirm this makes live model calls (owner-gated spend)")
    a = p.parse_args(argv)
    if not a.live:
        print("refused: live model calls need --live and the owner's spend approval")
        return 2
    from synapse.evals.regate import graded_client  # lazy: regate imports the gate, which imports the harness
    client = graded_client(a.agent, a.max_tokens)  # the harness: subject on the agent's entry, judge on eval.judge's
    reflector = ClaudeClient(a.max_tokens, role="optimiser")  # the rewrite is the optimiser role's own entry
    res = optimise(a.agent, ClaudeProposer(reflector), harness_scorer(client, a.agent),
                   lambda: client.ledger.cost_usd() + reflector.ledger.cost_usd(),
                   budget_usd=a.budget_usd, rounds=a.rounds, run_id=a.run_id)
    print(f"{res.agent}: parent {res.parent} {res.parent_mean:.2f} -> best {res.best_mean:.2f}, spent ${res.spent_usd:.2f}, stopped {res.stopped}")
    print(f"proposed {res.change.version} (candidate; gate and a person decide)" if res.change else "no proposal")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
