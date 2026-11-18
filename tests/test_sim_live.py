"""One live scenario through the real agent and caller. Costs tokens: run only with -m claude, under a time limit:
perl -e 'alarm 600; exec @ARGV' .venv/bin/python -m pytest -m claude tests/test_sim_live.py -q"""
import asyncio
import json
import os
from datetime import datetime, timezone
from pathlib import Path

import pytest

from synapse.evals.client import ClaudeClient
from synapse.evals.harness import Outcome
from synapse.sim.grade import grade
from synapse.sim.scenario import load_scenarios

BUDGET = 60_000
RESULTS = Path(__file__).resolve().parents[1] / "results" / "sim"


@pytest.mark.claude
def test_one_scenario_live():
    client = ClaudeClient(BUDGET)
    scenario = next(s for s in load_scenarios("lost_card", "held_out") if s.id == "freeze-debit-direct")
    r = asyncio.run(grade(client, scenario, None, RESULTS / "audit"))
    RESULTS.mkdir(parents=True, exist_ok=True)
    path = RESULTS / f"smoke-{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}.json"
    fd = os.open(path, os.O_CREAT | os.O_WRONLY | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump({"scenario": r.scenario_id, "outcome": r.outcome.value, "reasons": r.reasons,
                   "input_tokens": r.usage.input_tokens, "output_tokens": r.usage.output_tokens,
                   "used": client.used}, f)
    assert r.outcome != Outcome.UNGRADED
    assert r.usage.input_tokens > 0
    assert client.used <= BUDGET
