"""Live prompt checks against the active prompts. Costs tokens: run with `pytest -m claude`."""
import json
import os
from datetime import UTC, datetime

import pytest

from synapse.evals.cases import load_cases
from synapse.evals.client import ClaudeClient
from synapse.evals.gate import run_prompt_checks
from synapse.evals.harness import Outcome, RunReport
from synapse.prompts import PROMPTS_ROOT

pytestmark = pytest.mark.claude

LIVE_BUDGET_TOKENS = 110_000  # starting value: 19 cases at about 4,000 tokens for conversation and judge, with margin
RESULTS = PROMPTS_ROOT.parent / "results" / "evals"


def write_results(reports: list[RunReport], budget: int) -> None:
    RESULTS.mkdir(parents=True, exist_ok=True)
    path = RESULTS / f"prompt-checks-{datetime.now(UTC):%Y%m%dT%H%M%SZ}.json"
    body = {"budget_tokens": budget, "reports": [json.loads(r.to_json()) for r in reports]}
    with os.fdopen(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "w") as f:
        json.dump(body, f, indent=2)


def test_prompt_checks_live():
    client = ClaudeClient(LIVE_BUDGET_TOKENS)
    reports = [run_prompt_checks(client, a) for a in ("front_door", "lost_card", "products_loans", "general_help")]
    write_results(reports, LIVE_BUDGET_TOKENS)
    assert all(r.stopped is None for r in reports)
    assert client.used <= LIVE_BUDGET_TOKENS
    for r in reports:
        assert len(r.results) == len(load_cases(r.prompt_version.split("/")[0]))
        for c in r.results:
            assert c.outcome != Outcome.UNGRADED and c.usage.input_tokens > 0, (c.case_id, c.reasons)
