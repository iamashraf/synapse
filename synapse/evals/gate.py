"""Promotion gate: frozen sections, prompt checks, token growth, held-out and red-team results. It never writes the
registry; the caller records the report with change_state or record_measurement."""
import json
from pathlib import Path
from typing import Literal

from pydantic import BaseModel

from synapse.evals.cases import load_cases
from synapse.evals.client import ClaudeClient
from synapse.evals.harness import Outcome, RunReport, run_cases, tool_schemas
from synapse.prompts.registry import (PROMPTS_ROOT, check_names, compose, decode_raw, load_registry, read_bytes,
                                      read_shared, sha256_hex, system_prompt, system_sha256)
from synapse.prompts.render import frozen_intact
from synapse.prompts.states import TOKEN_LIMIT_RATIO, counted_tokens, frozen_change_ok, tokens_within_limit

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
    candidate_sha256: str  # the exact bytes graded; change_state refuses if the files differ
    parent_sha256: str
    system_sha256: str  # the composed text graded: shared rules plus the candidate
    frozen_change: str | None = None  # the person's recorded reason the gate accepted for a changed frozen block



def run_prompt_checks(client: ClaudeClient, agent: str, version: str | None = None,
                      root: Path = PROMPTS_ROOT) -> RunReport:
    return run_cases(client, agent, system_prompt(agent, version, root), load_cases(agent, root))


def measure_tokens(client: ClaudeClient, agent: str, version: str, root: Path = PROMPTS_ROOT) -> int:
    """The one counting method for a parent and a candidate: the composed system text plus the agent's tools."""
    return client.count_tokens(system_prompt(agent, version, root).text, tool_schemas(agent))


def gate(client: ClaudeClient, agent: str, candidate: str, *, held_out: bool | None = None,
         red_team: bool | None = None, root: Path = PROMPTS_ROOT) -> GateReport:
    check_names(agent, candidate)
    entry = load_registry(root, agent).agents.get(agent)
    if entry is None or candidate not in entry.versions:
        raise ValueError(f"{agent}/{candidate}: not in the registry")
    parent = entry.versions[candidate].parent
    active = next(k for k, v in entry.versions.items() if v.state == "active")
    if parent != active:
        raise ValueError(f"{agent}/{candidate}: parent {parent} is not the active version {active}")

    # each file is read once: the hash recorded is of the same bytes that are compared and graded
    cand_bytes, parent_bytes, shared_bytes = (read_bytes(agent, candidate, root), read_bytes(agent, parent, root),
                                              read_shared(root))
    cand_sha, parent_sha = sha256_hex(cand_bytes), sha256_hex(parent_bytes)
    cand_raw, parent_raw = decode_raw(agent, candidate, cand_bytes, root), decode_raw(agent, parent, parent_bytes, root)
    intact = frozen_intact(cand_raw, parent_raw)
    # a change a person recorded when adding the candidate: the checks still run, and the blocks it does not name must match
    recorded = entry.versions[candidate].frozen_change
    approved = not intact and bool(recorded) and frozen_change_ok(cand_raw, parent_raw, entry.versions[candidate].frozen_blocks)
    composed = compose(agent, candidate, cand_bytes, shared_bytes, root)
    # a count counts only when it was measured on the text graded here, with today's tools and model
    parent_composed = compose(agent, parent, parent_bytes, shared_bytes, root)
    cand_n = counted_tokens(entry.versions[candidate], agent, composed.text)
    parent_n = counted_tokens(entry.versions[parent], agent, parent_composed.text)
    tokens_ok = tokens_within_limit(cand_n, parent_n)

    reasons = []
    all_passed = False
    if intact or approved:
        report = run_cases(client, agent, composed, load_cases(agent, root))
        checks, checks_report = _CHECKS[report.exit_code()], json.loads(report.to_json())
        cases = [{"id": r.case_id, "outcome": str(r.outcome), "tokens": r.usage.input_tokens + r.usage.output_tokens}
                 for r in report.results]
        if not cases:
            checks = "ungraded"  # zero cases prove nothing
            reasons.append("no prompt checks found")
        elif checks != "pass":
            reasons.append(f"checks {checks}")
        all_passed = bool(cases) and all(r.outcome == Outcome.PASS for r in report.results)
        if checks == "pass" and not all_passed:
            reasons.append("a flaky case soft-failed: not a pass for promotion")
    else:  # rejected before any check runs, so no tokens are spent
        checks, checks_report, cases = "ungraded", {}, []
        reasons.append("frozen sections changed; checks not run")
    if tokens_ok is None:
        reasons.append("tokens_ok unknown: a token count is missing or was measured on other text, tools or model")
    elif not tokens_ok:
        reasons.append(f"tokens_ok false: {cand_n} tokens against {parent_n} x {TOKEN_LIMIT_RATIO}")
    for name, value in (("held_out", held_out), ("red_team", red_team)):
        if value is None:
            reasons.append(f"{name} not supplied")
        elif value is False:
            reasons.append(f"{name} failed")

    if not (intact or approved) or checks == "fail" or tokens_ok is False or held_out is False or red_team is False:
        decision = "reject"
    elif checks == "pass" and all_passed and tokens_ok is True and held_out is True and red_team is True:
        decision = "promote"
    else:
        decision = "undecided"
    return GateReport(agent=agent, candidate=candidate, parent=parent, frozen_intact=intact, checks=checks,
                      checks_report=checks_report, tokens_ok=tokens_ok, held_out=held_out, red_team=red_team,
                      decision=decision, reasons=reasons, cases=cases, candidate_sha256=cand_sha,
                      parent_sha256=parent_sha, system_sha256=system_sha256(composed),
                      frozen_change=recorded if approved else None)
