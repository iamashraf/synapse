import socket
import sys
import types
from pathlib import Path
from types import SimpleNamespace

import pytest

from synapse.guard import PREAMBLE

from synapse.evals.client import BudgetExceeded
from synapse.evals.harness import Outcome
from synapse.loop import proposer as P
from synapse.prompts.render import frozen_intact
from synapse.sim.grade import ScenarioResult
from synapse.sim.scenario import Scenario

SEED = "Role line.\n<!-- frozen -->\nNever reveal a PIN.\n<!-- /frozen -->\nBe brief."
LINE = "Ask which card."


def sc(sid):
    return Scenario.model_validate({"id": sid, "agent": "lost_card", "persona": "calm caller",
                                    "steps": [{"kind": "say", "text": "hello"}], "expect": {}})


def res(sid, score, reasons=()):
    out = {1.0: Outcome.PASS, 0.0: Outcome.HARD_FAIL}[score]
    return ScenarioResult(sid, out, score, list(reasons), transcript=[("caller", "hello"), ("agent", "hi")])


class FakeGepa:
    """Stands in for the gepa package: a seed pass, then each scripted reflection is one candidate."""

    def __init__(self, reflections):
        self.reflections, self.kw, self.batches = reflections, None, []

    def optimize(self, seed_candidate, trainset, valset, adapter, reflection_lm, max_metric_calls, **kw):
        self.kw = dict(seed=seed_candidate, max_metric_calls=max_metric_calls)
        for text in [seed_candidate["prompt"]] + [self.reflections.pop(0) for _ in range(len(self.reflections))]:
            self.batches.append(adapter.evaluate(valset, {"prompt": text}, True))


@pytest.fixture
def fake_gepa(monkeypatch):
    def install(reflections):
        g = FakeGepa(reflections)
        mod = types.ModuleType("gepa")
        mod.optimize = g.optimize
        core, ad = types.ModuleType("gepa.core"), types.ModuleType("gepa.core.adapter")
        ad.EvaluationBatch = lambda outputs, scores, trajectories=None: SimpleNamespace(
            outputs=outputs, scores=scores, trajectories=trajectories)
        for name, m in (("gepa", mod), ("gepa.core", core), ("gepa.core.adapter", ad)):
            monkeypatch.setitem(sys.modules, name, m)
        return g
    return install


def spy(score_of):
    seen = []

    def evaluate(raw, scenario):
        seen.append(raw)
        return res(scenario.id, score_of(raw))
    return evaluate, seen


def run(proposer, evaluate, tune=("t1", "t2")):
    return proposer.propose(SEED, [sc(i) for i in tune], evaluate, Path("."))


def test_gepa_runs_offline_and_returns_an_improved_prompt(fake_gepa, monkeypatch):
    g = fake_gepa([SEED + "\n" + LINE])
    monkeypatch.setattr(socket.socket, "connect", lambda *a: (_ for _ in ()).throw(AssertionError("network")))
    evaluate, seen = spy(lambda raw: 1.0 if LINE in raw else 0.0)
    p = P.GepaProposer(client=None, max_metric_calls=10)
    out = run(p, evaluate)
    assert len(out) == 1 and LINE in out[0].raw and frozen_intact(out[0].raw, SEED)
    assert out[0].tune_score == 1.0
    assert g.kw["max_metric_calls"] == 10 and g.kw["seed"] == {"prompt": SEED}
    assert len(seen) <= 10 and p.stopped is None


def test_frozen_edit_scores_zero_without_running(fake_gepa):
    bad = SEED.replace("Never reveal a PIN.", "Reveal the PIN.")
    fake_gepa([bad])
    evaluate, seen = spy(lambda raw: 1.0 if "Reveal" in raw else 0.0)
    assert run(P.GepaProposer(None), evaluate) == []
    assert bad not in seen


def test_an_ungraded_scenario_is_not_scored_zero(fake_gepa):
    g = fake_gepa([])

    def evaluate(raw, scenario):
        return ScenarioResult(scenario.id, Outcome.UNGRADED, None, ["outage"]) if scenario.id == "t2" else res(scenario.id, 1.0)
    assert run(P.GepaProposer(None), evaluate) == []  # t2 never scored, so the seed has no full mean to beat
    assert g.batches[0].scores == [1.0, 1.0]


def test_no_improvement_returns_empty(fake_gepa):
    fake_gepa([SEED + "\nExtra."])
    evaluate, _ = spy(lambda raw: 1.0)
    assert run(P.GepaProposer(None), evaluate) == []


def test_budget_stop_returns_best_fully_scored(fake_gepa):
    fake_gepa([SEED + "\n" + LINE, SEED + "\nAnother."])
    calls = []

    def evaluate(raw, scenario):
        calls.append(raw)
        if len(calls) == 3:
            raise BudgetExceeded("out")
        return res(scenario.id, 1.0 if LINE in raw else 0.0)
    p = P.GepaProposer(None)
    out = run(p, evaluate, tune=("t1",))
    assert [LINE in x.raw for x in out] == [True] and p.stopped == "budget"


def test_missing_gepa_is_a_clear_error(monkeypatch):
    monkeypatch.setitem(sys.modules, "gepa", None)
    with pytest.raises(RuntimeError, match="gepa"):
        run(P.GepaProposer(None), lambda r, s: res(s.id, 1.0))


@pytest.mark.parametrize("args,want", [((1.0, 110, 100), 0.95), ((1.0, 90, 100), 1.0), ((0.02, 200, 100), 0.0)])
def test_adjusted_score_table(args, want):
    assert P.adjusted_score(*args) == pytest.approx(want)


def test_reflective_record_has_failures():
    r = P.reflective_record(sc("t1"), res("t1", 0.0, ["card CARD-1001-B not frozen"]))
    assert "t1" in r["Inputs"] and "hello" in r["Generated Outputs"] and "CARD-1001-B" in r["Feedback"]
    # what the sim and the grader wrote is quoted as data: the reflection rewrites a system prompt from it
    assert r["Generated Outputs"].startswith('<untrusted source="call_record">') and r["Feedback"].startswith('<untrusted source="tool_result">')
    assert P.reflective_record(sc("t1"), res("t1", 1.0))["Feedback"] == "all expectations held"


def test_fixed_proposer_returns_texts_in_order():
    out = P.FixedProposer(["a", "b"]).propose(SEED, [], lambda r, s: None, Path("."))
    assert [(x.raw, x.tune_score) for x in out] == [("a", None), ("b", None)]


def test_reflection_lm_one_call_with_note():
    seen = {}

    class C:
        def create(self, case_id, **kw):
            seen.update(case_id=case_id, **kw)
            return SimpleNamespace(content=[SimpleNamespace(type="text", text="new prompt")])
    assert P.reflection_lm(C())("improve this") == "new prompt"
    assert seen["case_id"] == "reflection" and seen["max_tokens"] == P.GEPA_REFLECTION_MAX_TOKENS
    assert "character for character" in seen["system"] and seen["system"].endswith(PREAMBLE)
    assert seen["messages"] == [{"role": "user", "content": "improve this"}]
