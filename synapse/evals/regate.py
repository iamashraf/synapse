"""Grade the ACTIVE prompt of an agent on another model and record the verdict under that model (decision 0069).

The prompt text does not change, so nothing is compared with a parent: the checks run on the subject model, the prompt's
token count is measured on it, and the registry keeps the verdict in model_gates. The active version stays active.
The judge is the eval.judge role, never the subject: a model does not grade itself."""
import argparse
import json
import os
import sys
from datetime import UTC, datetime
from pathlib import Path

from synapse.evals.client import ClaudeClient
from synapse.evals.gate import GateReport, grade, measure_tokens
from synapse.evals.promote import RESULTS
from synapse.prompts.registry import (PROMPTS_ROOT, check_names, compose, load_registry, read_bytes, read_shared,
                                      sha256_hex, system_sha256)
from synapse.prompts.states import Change, record_model_gate, token_input_sha256
from synapse.providers.config import ConfigError, load_config
from synapse.providers.errors import ModelRejected
from synapse.providers.factory import make_sdk
from synapse.providers.registry import Providers

WINDOW_SHARE = 0.5  # starting value: the prompt and its tools may fill at most half of the entry's declared window


class Refused(Exception):
    """A refusal before any model call; the message names the entry and the rule."""


class SplitClient(ClaudeClient):
    """The subject answers the conversation; the forced-tool calls the judge makes (ask_judge) go to the judge's SDK.
    Both are billed to one budget."""

    def __init__(self, budget_tokens: int, subject_sdk, judge_sdk):
        super().__init__(budget_tokens, sdk=subject_sdk)
        self._judge = judge_sdk

    def _label(self, kwargs: dict) -> str:
        return "eval.judge" if "tool_choice" in kwargs else "voice"

    def _target(self, kwargs: dict):
        return self._judge if "tool_choice" in kwargs else self._sdk


def build_client(registry: Providers, entry: str, budget_tokens: int, *, judge_sdk=None) -> SplitClient:
    if entry not in registry.cfg.providers:
        raise Refused(f"entry {entry} is not in providers")
    judge_entry = registry.resolve("eval.judge").entry_name
    j, sub = registry.cfg.providers[judge_entry], registry.cfg.providers[entry]
    if judge_entry == entry or (j.model, j.base_url) == (sub.model, sub.base_url):  # a model does not grade itself
        raise Refused(f"eval.judge is entry {judge_entry} and the subject is entry {entry}: the same model on the same "
                      f"endpoint would grade itself; set [roles.\"eval.judge\"] to another entry")
    for role, name in (("eval.judge", judge_entry), ("voice", entry)):  # the judge forces tools, the subject is a voice model
        if problem := registry._entry_problem(role, name, egress=None):
            raise Refused(problem)
    return SplitClient(budget_tokens, make_sdk("voice", registry=registry, entry=entry),
                       judge_sdk if judge_sdk is not None else make_sdk("eval.judge", registry=registry))


def graded_client(agent: str | None, budget_tokens: int) -> SplitClient:
    """The client the gates grade with: the subject on the entry callers of `agent` hear (None: the voice role's), the judge
    on eval.judge's, which is a stronger tier. A plain ClaudeClient would send the subject's turns to the judge's model."""
    from synapse.control.observers import OBSERVERS
    from synapse.providers.factory import make_client
    from synapse.providers.roles import subject_for
    if agent in OBSERVERS:  # an observer's own call forces its tool, which SplitClient would send to the judge; no observer case is judged
        return make_client("observer", budget_tokens=budget_tokens)
    reg = Providers(load_config())
    return build_client(reg, subject_for(agent, reg.cfg) if agent else reg.resolve("voice").entry_name, budget_tokens)


def regate(client: ClaudeClient, agent: str, *, held_out: bool, red_team: bool, root: Path = PROMPTS_ROOT,
           results_dir: Path = RESULTS) -> tuple[GateReport, Change | None]:
    check_names(agent)
    entry = load_registry(root, agent).agents.get(agent)  # one active version, files match their hashes
    if entry is None:
        raise ValueError(f"{agent}: not in the registry")
    version = next(k for k, v in entry.versions.items() if v.state == "active")
    raw, shared = read_bytes(agent, version, root), read_shared(root)
    composed, sha = compose(agent, version, raw, shared, root), sha256_hex(raw)
    model, resolved = client.model, client.resolved

    try:
        count = measure_tokens(client, agent, version, root)  # first: a model that gives no usage stops here, cheaply
    except ModelRejected:
        count = None
    window = resolved.capabilities.context_window if resolved else None
    limit = int(window * WINDOW_SHARE) if window else None
    tokens_ok = None if count is None else (limit is None or count <= limit)
    checks, checks_report, cases, all_passed, reasons = grade(client, agent, composed, root)
    if tokens_ok is None:
        reasons.append("tokens_ok unknown: the model reported no usage for the token count")
    elif not tokens_ok:
        reasons.append(f"tokens_ok false: {count} tokens against a limit of {limit}")
    for name, value in (("held_out", held_out), ("red_team", red_team)):
        if not value:
            reasons.append(f"{name} failed")
    if checks == "fail" or tokens_ok is False or not held_out or not red_team:
        decision = "reject"
    elif checks == "pass" and all_passed and tokens_ok:
        decision = "promote"
    else:
        decision = "undecided"
    report = GateReport(agent=agent, model=model, candidate=version, parent=version, frozen_intact=True, checks=checks,
                        checks_report=checks_report, tokens_ok=tokens_ok, held_out=held_out, red_team=red_team,
                        decision=decision, reasons=reasons, cases=cases, candidate_sha256=sha, parent_sha256=sha,
                        system_sha256=system_sha256(composed))
    results_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    fd = os.open(results_dir / f"regate-{agent}-{version}-{stamp}.json", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(report.model_dump(), f, indent=2)
    if decision == "undecided":
        return report, None
    stored = {**report.model_dump(), "entry": resolved.entry_name if resolved else None, "token_count": count,
              "token_method": client.count_method, "token_limit": limit,
              "token_input_sha256": token_input_sha256(agent, composed.text, model)}
    return report, record_model_gate(agent, version, model, stored, root=root)


def main(argv: list[str]) -> int:
    p = argparse.ArgumentParser(prog="python -m synapse.evals.regate")
    p.add_argument("agent")
    p.add_argument("--provider", required=True, help="the providers entry to grade the active prompt on")
    p.add_argument("--held-out", choices=("pass", "fail"), required=True)
    p.add_argument("--red-team", choices=("pass", "fail"), required=True)
    p.add_argument("--budget", type=int, default=60000)
    a = p.parse_args(argv)
    try:
        client = build_client(Providers(load_config()), a.provider, a.budget)
        report, change = regate(client, a.agent, held_out=a.held_out == "pass", red_team=a.red_team == "pass")
    except (Refused, ConfigError, ValueError) as e:
        print(f"refused: {e}", file=sys.stderr)
        return 2
    print(f"decision: {report.decision} (model {report.model})")
    for role, row in client.ledger.summary()["agents"].items():  # cost by role (None: a model with no price row)
        print(f"cost {role}: {row['cost_usd']} USD, {row['input'] + row['cache_read'] + row['cache_creation']} in, {row['output']} out")
    for r in report.reasons:
        print(f"reason: {r}")
    print(f"commit subject: {change.message}" if change else "no state change")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
