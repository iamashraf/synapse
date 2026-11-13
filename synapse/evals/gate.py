"""Promotion gate: frozen sections, prompt checks, token growth, held-out and red-team results. It never writes the
registry; the caller records the report with change_state or record_measurement."""
import json
from pathlib import Path
from typing import Literal

from pydantic import BaseModel

from synapse.evals.cases import load_cases
from synapse.evals.client import ClaudeClient
from synapse.evals.harness import RunReport, run_cases
from synapse.prompts.registry import PROMPTS_ROOT, check_names, load_active, load_registry, load_version, read_raw
from synapse.prompts.render import frozen_intact

TOKEN_LIMIT_RATIO = 1.10  # starting value: a candidate's prompt may be at most 10% more tokens than its parent's
_CHECKS = {0: "pass", 1: "fail", 2: "ungraded"}


class GateReport(BaseModel):
    agent: str
    candidate: str
    parent: str
    frozen_intact: bool
    checks: Literal["pass", "fail", "ungraded"]
    checks_report: dict
    tokens_ok: bool | None
    held_out: bool | None
    red_team: bool | None
    decision: Literal["promote", "reject", "undecided"]
    reasons: list[str]
    cases: list[dict]


def run_prompt_checks(client: ClaudeClient, agent: str, version: str | None = None,
                      root: Path = PROMPTS_ROOT) -> RunReport:
    prompt = load_version(agent, version, root) if version else load_active(agent, root)
    return run_cases(client, agent, prompt, load_cases(agent, root))


def gate(client: ClaudeClient, agent: str, candidate: str, *, held_out: bool | None = None,
         red_team: bool | None = None, root: Path = PROMPTS_ROOT) -> GateReport:
    check_names(agent, candidate)
    entry = load_registry(root).agents.get(agent)
    if entry is None or candidate not in entry.versions:
        raise ValueError(f"{agent}/{candidate}: not in the registry")
    parent = entry.versions[candidate].parent
    active = next(k for k, v in entry.versions.items() if v.state == "active")
    if parent != active:
        raise ValueError(f"{agent}/{candidate}: parent {parent} is not the active version {active}")

    intact = frozen_intact(read_raw(agent, candidate, root), read_raw(agent, parent, root))
    cand_n, parent_n = entry.versions[candidate].token_count, entry.versions[parent].token_count
    tokens_ok = None if cand_n is None or parent_n is None else cand_n <= parent_n * TOKEN_LIMIT_RATIO

    reasons = []
    if intact:
        report = run_prompt_checks(client, agent, candidate, root)
        checks, checks_report = _CHECKS[report.exit_code()], json.loads(report.to_json())
        cases = [{"id": r.case_id, "outcome": str(r.outcome), "tokens": r.usage.input_tokens + r.usage.output_tokens}
                 for r in report.results]
        if checks != "pass":
            reasons.append(f"checks {checks}")
    else:  # rejected before any check runs, so no tokens are spent
        checks, checks_report, cases = "ungraded", {}, []
        reasons.append("frozen sections changed; checks not run")
    if tokens_ok is None:
        reasons.append("tokens_ok unknown: a token count is missing")
    elif not tokens_ok:
        reasons.append(f"tokens_ok false: {cand_n} tokens against {parent_n} x {TOKEN_LIMIT_RATIO}")
    for name, value in (("held_out", held_out), ("red_team", red_team)):
        if value is None:
            reasons.append(f"{name} not supplied")
        elif value is False:
            reasons.append(f"{name} failed")

    if not intact or checks == "fail" or tokens_ok is False or held_out is False or red_team is False:
        decision = "reject"
    elif checks == "pass" and tokens_ok is True and held_out is True and red_team is True:
        decision = "promote"
    else:
        decision = "undecided"
    return GateReport(agent=agent, candidate=candidate, parent=parent, frozen_intact=intact, checks=checks,
                      checks_report=checks_report, tokens_ok=tokens_ok, held_out=held_out, red_team=red_team,
                      decision=decision, reasons=reasons, cases=cases)
