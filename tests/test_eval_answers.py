"""Answer-eval runner, metrics and the CI gate. Every model call is a fake; no test reads a held-out question file."""
import pytest

from synapse.evals.stats import wilson


def test_wilson_lives_in_stats_and_the_retrieval_script_reuses_it():
    from scripts import eval_retrieval
    lo, hi = wilson(34, 38)
    assert 0.74 < lo < 0.77 and 0.95 < hi < 0.98
    assert eval_retrieval.wilson is wilson
    assert wilson(0, 10)[0] == 0 and wilson(10, 10)[1] == pytest.approx(1)
