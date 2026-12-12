"""Promotion gate: frozen sections, prompt checks, token growth, held-out and red-team results. It never writes the
registry; the caller records the report with change_state or record_measurement."""
import json
from dataclasses import astuple
from pathlib import Path
from typing import Literal

from pydantic import BaseModel

from synapse.evals.cases import load_cases
from synapse.evals.client import ClaudeClient, Usage
from synapse.evals.harness import NOT_RUN, CaseResult, Outcome, RunReport, run_case, run_cases, tool_schemas
from synapse.prompts.registry import (PROMPTS_ROOT, check_names, compose, decode_raw, load_registry, read_bytes,
                                      read_shared, sha256_hex, system_prompt, system_sha256)
from synapse.prompts.render import frozen_intact
from synapse.studio.agent_registry import frozen_complete
from synapse.prompts.states import FIRST_VERSION_TOKEN_LIMIT, TOKEN_LIMIT_RATIO, counted_tokens, frozen_change_ok, tokens_within_limit

_CHECKS = {0: "pass", 1: "fail", 2: "ungraded"}
RESAMPLES = 2


def resample(client: ClaudeClient, case, system: str, tools: list[dict], first: CaseResult) -> CaseResult:
    """A soft fail (a judge verdict) is run again, up to RESAMPLES more times; the case passes with two of three passing
    samples. A hard fail on any sample is final, and so is an outage (ungraded: never a pass). Every sample is recorded.
    A flaky case keeps its own rule and is not run again."""
    if first.outcome != Outcome.SOFT_FAIL or first.flaky:
        return first
    runs = [first]
    while len(runs) < 1 + RESAMPLES:
        runs.append(run_case(client, case, system, tools))
        if runs[-1].outcome in (Outcome.HARD_FAIL, Outcome.UNGRADED):
            break
        if sum(r.outcome == Outcome.PASS for r in runs) >= 2 or sum(r.outcome == Outcome.SOFT_FAIL for r in runs) >= 2:
            break
    last = runs[-1]
    passed = sum(r.outcome == Outcome.PASS for r in runs) >= 2
    final = last if (passed or last.outcome != Outcome.SOFT_FAIL) else first
    usage = Usage(*map(sum, zip(*(astuple(r.usage) for r in runs))))
    return CaseResult(final.case_id, final.outcome, final.reasons, final.replies, final.scores, usage, final.flaky,
                      final.notes, [{"outcome": str(r.outcome), "reasons": r.reasons, "replies": r.replies} for r in runs])


class GateReport(BaseModel):
    agent: str
    model: str  # the model the checks ran on and the token counts were measured on
    candidate: str
    parent: str | None
    frozen_intact: bool
    checks: Literal["pass", "fail", "ungraded"]
    checks_report: dict
    tokens_ok: bool | None
    held_out: bool | None
    red_team: bool | None
    held_out_source: Literal["measured", "attested"] | None = None  # measured by this run, or a person's say-so (None: not supplied)
    red_team_source: Literal["measured", "attested"] | None = None
    decision: Literal["promote", "reject", "undecided"]
    reasons: list[str]
    cases: list[dict]
    candidate_sha256: str  # the exact bytes graded; change_state refuses if the files differ
    parent_sha256: str | None
    system_sha256: str  # the composed text graded: shared rules plus the candidate
    frozen_change: str | None = None  # the person's recorded reason the gate accepted for a changed frozen block
    parent_checks: Literal["pass", "fail", "ungraded"] | None = None  # the parent on the same checks (before); None: not run
    parent_cases: list[dict] = []  # per case, the parent's outcome and tokens; informational, never part of the decision



def grade(client: ClaudeClient, agent: str, composed, root: Path):
    """Run the agent's prompt checks (with resampling) on the text; returns (checks, checks_report, cases, all_passed, reasons)."""
    reasons = []
    cases_in = load_cases(agent, root)
    report = run_cases(client, agent, composed, cases_in)
    by_id, tools = {c.id: c for c in cases_in}, tool_schemas(agent)
    report.results = [resample(client, by_id[r.case_id], composed.text, tools, r) if r.case_id in by_id else r
                      for r in report.results]
    checks, checks_report = _CHECKS[report.exit_code()], json.loads(report.to_json())
    cases = [{"id": r.case_id, "outcome": str(r.outcome), "tokens": r.usage.input_tokens + r.usage.output_tokens,
              "samples": r.samples}
             for r in report.results]
    if not cases:
        checks = "ungraded"  # zero cases prove nothing
        reasons.append("no prompt checks found")
    elif checks != "pass":
        reasons.append(f"checks {checks}")
    all_passed = bool(cases) and all(r.outcome == Outcome.PASS for r in report.results)
    if checks == "pass" and not all_passed:
        reasons.append("a flaky case soft-failed: not a pass for promotion")
    return checks, checks_report, cases, all_passed, reasons


def grade_parent(client: ClaudeClient, agent: str, parent_composed, root: Path, reasons: list[str]) -> tuple[str, list[dict]]:
    """The before numbers: the parent prompt on the same checks as the candidate. It informs the reader and never
    decides. A run the token budget cut short is reported as not run, not as a parent failure."""
    checks, report, cases, _, _ = grade(client, agent, parent_composed, root)
    if any(r.get("reasons") == [NOT_RUN] for r in report.get("results", [])):
        reasons.append("parent comparison not run: token budget used up")
        return "ungraded", []
    return checks, cases


def run_prompt_checks(client: ClaudeClient, agent: str, version: str | None = None,
                      root: Path = PROMPTS_ROOT) -> RunReport:
    return run_cases(client, agent, system_prompt(agent, version, root), load_cases(agent, root))


def measure_tokens(client: ClaudeClient, agent: str, version: str, root: Path = PROMPTS_ROOT) -> int:
    """The one counting method for a parent and a candidate: the composed system text plus the agent's tools."""
    return client.count_tokens(system_prompt(agent, version, root).text, tool_schemas(agent))


def gate(client: ClaudeClient, agent: str, candidate: str, *, held_out: bool | None = None,
         red_team: bool | None = None, root: Path = PROMPTS_ROOT, held_out_source: Literal["measured", "attested"] = "attested",
         red_team_source: Literal["measured", "attested"] = "attested") -> GateReport:
    check_names(agent, candidate)
    entry = load_registry(root, agent).agents.get(agent)
    if entry is None or candidate not in entry.versions:
        raise ValueError(f"{agent}/{candidate}: not in the registry")
    parent = entry.versions[candidate].parent
    active = next((k for k, v in entry.versions.items() if v.state == "active"), None)
    first = active is None  # nothing active: a first activation, whatever the candidate's parent
    if not first and parent != active:
        raise ValueError(f"{agent}/{candidate}: parent {parent} is not the active version {active}")

    # each file is read once: the hash recorded is of the same bytes that are compared and graded
    cand_bytes, shared_bytes = read_bytes(agent, candidate, root), read_shared(root)
    parent_bytes = None if first else read_bytes(agent, parent, root)
    cand_sha, parent_sha = sha256_hex(cand_bytes), None if first else sha256_hex(parent_bytes)
    cand_raw = decode_raw(agent, candidate, cand_bytes, root)
    parent_raw = None if first else decode_raw(agent, parent, parent_bytes, root)
    intact = frozen_complete(cand_raw) if first else frozen_intact(cand_raw, parent_raw)
    # a change a person recorded when adding the candidate: the checks still run, and the blocks it does not name must match
    recorded = entry.versions[candidate].frozen_change
    approved = not first and not intact and bool(recorded) and frozen_change_ok(cand_raw, parent_raw, entry.versions[candidate].frozen_blocks)
    composed = compose(agent, candidate, cand_bytes, shared_bytes, root)
    # a count counts only when it was measured on the text graded here, with today's tools and model
    cand_n = counted_tokens(entry.versions[candidate], agent, composed.text, client.model)
    parent_composed = None
    if first:
        parent_n, tokens_ok = None, None if cand_n is None else cand_n <= FIRST_VERSION_TOKEN_LIMIT
    else:
        parent_composed = compose(agent, parent, parent_bytes, shared_bytes, root)
        parent_n = counted_tokens(entry.versions[parent], agent, parent_composed.text, client.model)
        tokens_ok = tokens_within_limit(cand_n, parent_n, entry.token_ceiling)

    reasons = []
    all_passed = False
    parent_checks, parent_cases = None, []
    if intact or approved:
        checks, checks_report, cases, all_passed, reasons = grade(client, agent, composed, root)
        if parent_composed is not None:
            parent_checks, parent_cases = grade_parent(client, agent, parent_composed, root, reasons)
    else:  # rejected before any check runs, so no tokens are spent
        checks, checks_report, cases = "ungraded", {}, []
        reasons.append("frozen sections changed; checks not run")
    if tokens_ok is None:
        reasons.append("tokens_ok unknown: a token count is missing or was measured on other text, tools or model")
    elif not tokens_ok:
        reasons.append(f"tokens_ok false: {cand_n} tokens over the first-version limit {FIRST_VERSION_TOKEN_LIMIT}" if first
                       else f"tokens_ok false: {cand_n} tokens against {parent_n} x {TOKEN_LIMIT_RATIO}")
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
    return GateReport(agent=agent, model=client.model, candidate=candidate, parent=parent, frozen_intact=intact, checks=checks,
                      checks_report=checks_report, tokens_ok=tokens_ok, held_out=held_out, red_team=red_team,
                      held_out_source=None if held_out is None else held_out_source,
                      red_team_source=None if red_team is None else red_team_source,
                      decision=decision, reasons=reasons, cases=cases, candidate_sha256=cand_sha,
                      parent_sha256=parent_sha, system_sha256=system_sha256(composed),
                      frozen_change=recorded if approved else None, parent_checks=parent_checks, parent_cases=parent_cases)
