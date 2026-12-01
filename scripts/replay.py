#!/usr/bin/env python3
"""Replay a recorded call's caller turns against a candidate prompt or model in the sandbox, and diff with the active version.

    python scripts/replay.py --call call.json (--candidate-prompt v004.md | --candidate-entry NAME) \
        [--agent lost_card] [--verify C1001:debit] [--budget 20000]

call.json is the staff detail record of one call (GET /staff/calls/{id}); only its masked transcript is used. --verify
verifies on the sandbox's seeded keypad first (the recorded verification is not in the transcript). Both runs spend
model tokens from one budget. Prints the report path (results/replay/<id>/report.json) and the diff counts, never text.
Exit 0 diffed, 2 refused or a run did not finish."""
import argparse
import json
import sys
from pathlib import Path

if __package__ in (None, ""):  # run as a file: the repo root on the path, as python -m would
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from synapse.evals.client import ClaudeClient
from synapse.loop.replay import RESULTS, Variant, replay, source_from
from synapse.providers.config import ConfigError
from synapse.sim.llm import BudgetedLLM
from synapse.sim.scenario import Keypad

DEFAULT_BUDGET = 20_000  # two runs of a 12-step call; the reserve stops a run before it passes this


def parse_verify(text: str) -> Keypad:
    customer, sep, card = text.partition(":")
    if not sep:
        raise ValueError("--verify is CUSTOMER:CARD, for example C1001:debit")
    return Keypad(customer=customer, card=card)


def _summary(report: dict) -> str:
    d = report["diff"]
    if d is None:
        return "no diff: " + ", ".join(f"{k} {report[k]['error']}" for k in ("active", "candidate") if report[k]["error"])
    cost = "unpriced" if d["cost_usd"] is None else f"{d['cost_usd']:+.6f} USD"
    ft = d["first_token_s"]
    return (f"tool calls +{len(d['tool_calls']['added'])} -{len(d['tool_calls']['removed'])}; "
            f"refusals +{len(d['refusals']['added'])} -{len(d['refusals']['removed'])}; cost {cost}; "
            f"first token p50 {ft['active']['p50']} -> {ft['candidate']['p50']} s")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="replay")
    ap.add_argument("--call", type=Path, required=True)
    ap.add_argument("--agent")
    ap.add_argument("--candidate-prompt", type=Path)
    ap.add_argument("--candidate-entry")
    ap.add_argument("--verify")
    ap.add_argument("--budget", type=int, default=DEFAULT_BUDGET)
    a = ap.parse_args(argv)
    if not (a.candidate_prompt or a.candidate_entry):
        print("refused: name a candidate (--candidate-prompt or --candidate-entry)", file=sys.stderr)
        return 2
    try:
        src = source_from(json.loads(a.call.read_text()), a.agent)
        verify = parse_verify(a.verify) if a.verify else None
        raw = a.candidate_prompt.read_text() if a.candidate_prompt else None
        client = ClaudeClient(a.budget, role="voice")  # the budget holder; every caller turn is scripted, so it sends nothing
    except (OSError, ValueError, ConfigError) as e:  # ValidationError and JSONDecodeError are ValueErrors
        print(f"refused: {e}", file=sys.stderr)
        return 2
    active = Variant("active", None, lambda: BudgetedLLM(client, "replay-active"))
    candidate = Variant("candidate", raw, lambda: BudgetedLLM(client, "replay-candidate", entry=a.candidate_entry),
                        entry=a.candidate_entry)
    report = replay(client, src, active, candidate, verify=verify)
    print(RESULTS / report["replay_id"] / "report.json")
    print(_summary(report))
    return 0 if report["diff"] is not None else 2


if __name__ == "__main__":
    sys.exit(main())
