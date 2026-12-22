"""KNOWLEDGE_TIMEOUT_S: one value the worker, the tool spec, the router and the latency report all derive from."""
import os
import subprocess
import sys

import pytest

from synapse.knowledge.timeout import knowledge_timeout_s


def test_default_is_two_and_a_half_seconds(monkeypatch):
    monkeypatch.delenv("KNOWLEDGE_TIMEOUT_S", raising=False)
    assert knowledge_timeout_s() == 2.5


def test_the_env_value_is_read(monkeypatch):
    monkeypatch.setenv("KNOWLEDGE_TIMEOUT_S", "5")
    assert knowledge_timeout_s() == 5.0


@pytest.mark.parametrize("bad", ["0", "-1", "nan", "inf", "soon", ""])
def test_a_value_that_is_not_above_zero_stops_start_up(monkeypatch, bad):
    monkeypatch.setenv("KNOWLEDGE_TIMEOUT_S", bad)
    with pytest.raises(ValueError, match="KNOWLEDGE_TIMEOUT_S"):
        knowledge_timeout_s()


def test_the_derived_budgets_follow_it():
    # a fresh interpreter: reloading these modules would leave other tests holding stale classes
    code = ("from synapse.knowledge.ground import router; from synapse.tools import spec; from synapse.workers import knowledge;"
            "print(knowledge.TIMEOUT, knowledge.PREFETCH_BUDGET, round(router.SEARCH_BUDGET_S, 3), spec.TIMEOUTS['search_knowledge'])")
    out = subprocess.run([sys.executable, "-c", code], env={**os.environ, "KNOWLEDGE_TIMEOUT_S": "5"}, capture_output=True, text=True, check=True)
    assert out.stdout.split() == ["5.0", "5.5", "4.8", "5.0"]
