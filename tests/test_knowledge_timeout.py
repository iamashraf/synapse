"""KNOWLEDGE_TIMEOUT_S: one value the worker, the tool spec, the router and the latency report all derive from."""
import os
import subprocess
import sys

import pytest

from synapse.knowledge.timeout import knowledge_timeout_s


def test_the_code_default_is_six_and_a_half_seconds(monkeypatch):
    monkeypatch.delenv("KNOWLEDGE_TIMEOUT_S", raising=False)
    assert knowledge_timeout_s() == 6.5


def test_the_env_value_is_read(monkeypatch):
    monkeypatch.setenv("KNOWLEDGE_TIMEOUT_S", "5")
    assert knowledge_timeout_s() == 5.0


@pytest.mark.parametrize("bad", ["0", "-1", "nan", "inf", "soon", "", "0.2", "0.49"])
def test_a_value_below_the_half_second_floor_stops_start_up(monkeypatch, bad):
    monkeypatch.setenv("KNOWLEDGE_TIMEOUT_S", bad)
    with pytest.raises(ValueError, match="KNOWLEDGE_TIMEOUT_S"):
        knowledge_timeout_s()


def test_the_floor_itself_is_accepted(monkeypatch):
    monkeypatch.setenv("KNOWLEDGE_TIMEOUT_S", "0.5")
    assert knowledge_timeout_s() == 0.5


def test_the_error_names_the_floor(monkeypatch):
    monkeypatch.setenv("KNOWLEDGE_TIMEOUT_S", "0.2")
    with pytest.raises(ValueError, match=r"KNOWLEDGE_TIMEOUT_S must be a float from 0\.5"):
        knowledge_timeout_s()


def test_the_derived_budgets_follow_it():
    # a fresh interpreter: reloading these modules would leave other tests holding stale classes
    code = ("from synapse.knowledge.ground import router; from synapse.tools import spec; from synapse.workers import knowledge_search;"
            "print(knowledge_search.TIMEOUT, knowledge_search.PREFETCH_BUDGET, round(router.SEARCH_BUDGET_S, 3), spec.TIMEOUTS['search_knowledge'])")
    out = subprocess.run([sys.executable, "-c", code], env={**os.environ, "KNOWLEDGE_TIMEOUT_S": "5"}, capture_output=True, text=True, check=True)
    assert out.stdout.split() == ["5.0", "5.5", "4.8", "5.0"]
