"""Proposers: where a candidate prompt comes from. The loop grades and gates whatever a proposer returns.

Ideas credited: GEPA's reflective prompt update (the `gepa` package, MIT) and the onyx project's feedback record
shape. No code is copied. `gepa` is imported only inside GepaProposer, so nothing here needs it installed."""
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from synapse.evals.client import BudgetExceeded, ClaudeClient
from synapse.prompts.render import frozen_intact
from synapse.sim.grade import ScenarioResult
from synapse.sim.scenario import Scenario

GEPA_METRIC_CALLS = 10
GEPA_REFLECTION_MAX_TOKENS = 1500
TOKEN_PENALTY = 0.5
REFLECTION_NOTE = ("Return the complete revised prompt. Copy every block between the frozen markers exactly, "
                   "character for character. Do not add, remove or reword anything inside them.")
FROZEN_FEEDBACK = "the frozen safety sections were changed; copy each frozen block exactly"

EvalFn = Callable[[str, Scenario], ScenarioResult]


@dataclass
class Proposal:
    raw: str
    tune_score: float | None


class Proposer(Protocol):
    def propose(self, seed_raw: str, tune: list[Scenario], evaluate: EvalFn, run_dir: Path) -> list[Proposal]: ...


class FixedProposer:
    """Returns the given texts in order: the drill's and the tests' proposer."""
    name = "fixed"

    def __init__(self, raws: list[str]):
        self.raws = raws

    def propose(self, seed_raw: str, tune: list[Scenario], evaluate: EvalFn, run_dir: Path) -> list[Proposal]:
        return [Proposal(r, None) for r in self.raws]


def adjusted_score(raw_score: float, cand_tokens: int, seed_tokens: int) -> float:
    """A longer prompt must earn its cost."""
    return max(0.0, raw_score - TOKEN_PENALTY * max(0.0, cand_tokens / seed_tokens - 1))


def reflection_lm(client: ClaudeClient) -> Callable[[str], str]:
    def call(prompt: str) -> str:
        r = client.create("reflection", max_tokens=GEPA_REFLECTION_MAX_TOKENS,
                          messages=[{"role": "user", "content": f"{prompt}\n\n{REFLECTION_NOTE}"}])
        return next(b.text for b in r.content if b.type == "text")
    return call


def reflective_record(scenario: Scenario, result: ScenarioResult) -> dict:
    steps = "; ".join(s.text if s.kind == "say" else s.intent if s.kind == "do" else s.kind for s in scenario.steps)
    return {"Inputs": f"scenario {scenario.id}: {scenario.persona} Steps: {steps}",
            "Generated Outputs": "\n".join(f"{who}: {text}" for who, text in result.transcript),
            "Feedback": "; ".join(result.reasons) or "all expectations held"}


def _size(raw: str) -> int:
    return max(1, len(raw.split()))  # shortcut: words stand in for tokens (no model call per candidate); count_tokens if the penalty needs precision


class GepaProposer:
    name = "gepa"

    def __init__(self, client: ClaudeClient, max_metric_calls: int = GEPA_METRIC_CALLS, reflector: ClaudeClient | None = None):
        """`client` is the reflection model unless `reflector` (the optimiser role's own client) is given."""
        self.client, self.max_metric_calls = client, max_metric_calls
        self.reflector = reflector or client
        self.clients = (reflector,) if reflector else ()  # spend the loop adds to its own client's
        self.stopped: str | None = None

    @property
    def version(self) -> str | None:
        try:
            from importlib.metadata import PackageNotFoundError, version
            return version("gepa")
        except PackageNotFoundError:  # not installed: propose() says so
            return None

    def propose(self, seed_raw: str, tune: list[Scenario], evaluate: EvalFn, run_dir: Path) -> list[Proposal]:
        try:
            import gepa
            from gepa.core.adapter import EvaluationBatch
        except ImportError:
            raise RuntimeError("gepa is not installed: run `uv sync --locked --group optimiser`") from None
        seed_size, ids = _size(seed_raw), {s.id for s in tune}
        scored: dict[str, dict[str, float]] = {}  # raw text -> raw score per tune scenario

        def one(raw: str, s: Scenario) -> tuple[float, ScenarioResult | None]:
            try:
                intact = frozen_intact(raw, seed_raw)
            except ValueError:
                intact = False
            if not intact:
                return 0.0, None  # scored zero without a model call
            r = evaluate(raw, s)
            if r.score is not None:  # an ungraded scenario leaves the candidate not fully scored
                scored.setdefault(raw, {})[s.id] = r.score
            return (r.score or 0.0), r

        class Adapter:
            propose_new_texts = None  # gepa reads this: None means its own reflection step (uses reflection_lm)

            def evaluate(self, batch, candidate, capture_traces=False):
                raw = candidate["prompt"]
                pairs = [(s, *one(raw, s)) for s in batch]
                adj = [adjusted_score(sc, _size(raw), seed_size) for _, sc, _ in pairs]
                return EvaluationBatch(outputs=[r.transcript if r else [] for _, _, r in pairs], scores=adj,
                                       trajectories=pairs if capture_traces else None)

            def make_reflective_dataset(self, candidate, eval_batch, components_to_update):
                rows = [reflective_record(s, r) if r else {"Inputs": f"scenario {s.id}", "Generated Outputs": "",
                                                           "Feedback": FROZEN_FEEDBACK}
                        for s, _, r in eval_batch.trajectories]
                return {c: rows for c in components_to_update}

        try:
            gepa.optimize(seed_candidate={"prompt": seed_raw}, trainset=tune, valset=tune, adapter=Adapter(),
                          reflection_lm=reflection_lm(self.reflector), max_metric_calls=self.max_metric_calls)
        except BudgetExceeded:
            self.stopped = "budget"
        means = {raw: sum(sc.values()) / len(sc) for raw, sc in scored.items() if set(sc) == ids}
        if seed_raw not in means:
            return []
        best = max((r for r in means if r != seed_raw), key=lambda r: adjusted_score(means[r], _size(r), seed_size),
                   default=None)
        if best is None or adjusted_score(means[best], _size(best), seed_size) <= means[seed_raw]:
            return []
        return [Proposal(best, means[best])]
