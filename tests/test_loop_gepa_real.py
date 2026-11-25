"""The real gepa package (group `optimiser`) through GepaProposer, with a scripted reflection model: no live request.
gepa is an optional dependency: these tests skip when the group is not installed (`uv sync --locked --group pki --group optimiser`)."""
from types import SimpleNamespace

import pytest

from synapse.loop import proposer as P
from test_loop_proposer import LINE, SEED, res, run

gepa = pytest.importorskip("gepa")


class ReflectionClient:
    def create(self, case_id, **kw):
        return SimpleNamespace(content=[SimpleNamespace(type="text", text=SEED + "\n" + LINE)])


def test_real_gepa_is_installed_at_the_locked_pin():
    from importlib.metadata import version
    assert version("gepa") == "0.1.4" and callable(gepa.optimize)


def test_real_gepa_finds_the_improved_prompt_through_the_adapter():
    def evaluate(raw, scenario):
        return res(scenario.id, 1.0 if LINE in raw else 0.0)
    out = run(P.GepaProposer(ReflectionClient(), max_metric_calls=12), evaluate)
    assert out and LINE in out[0].raw and out[0].tune_score == 1.0
