"""The one command for a human-run promotion: gate a candidate, keep the report, apply the decision.

It never runs git (the caller commits Change.files with Change.message) and prints no reply text."""
import argparse
import json
import os
import sys
from datetime import UTC, datetime
from pathlib import Path

from synapse.evals.client import ClaudeClient
from synapse.evals.gate import GateReport, gate
from synapse.prompts.registry import PROMPTS_ROOT
from synapse.prompts.states import Change, change_state, record_gate

RESULTS = Path(__file__).resolve().parents[2] / "results" / "evals"


def write_report(results_dir: Path, name: str, report: GateReport) -> None:
    """results_dir/<name>-<UTC stamp>-<pid>.json, mode 600; never overwrites an existing report."""
    results_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    fd = os.open(results_dir / f"{name}-{stamp}-{os.getpid()}.json", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(report.model_dump(), f, indent=2)


def promote(client: ClaudeClient, agent: str, candidate: str, *, held_out: bool, red_team: bool,
            root: Path = PROMPTS_ROOT, results_dir: Path = RESULTS, record_only: bool = False) -> tuple[GateReport, Change | None]:
    """record_only: a promote decision is kept on the candidate for a person to release in the console (Prompts)."""
    report = gate(client, agent, candidate, held_out=held_out, red_team=red_team, root=root)
    write_report(results_dir, f"gate-{agent}-{candidate}", report)
    if report.decision == "promote" and record_only:
        return report, record_gate(agent, candidate, report.model_dump(), root=root)
    if report.decision == "promote":
        return report, change_state(agent, candidate, "active", "gate promote", gate=report.model_dump(), root=root)
    if report.decision == "reject":
        return report, change_state(agent, candidate, "rejected", "; ".join(report.reasons) or "gate reject",
                                    gate=report.model_dump(), root=root)
    return report, None


def main(argv: list[str]) -> int:
    p = argparse.ArgumentParser(prog="python -m synapse.evals.promote")
    p.add_argument("agent")
    p.add_argument("candidate")
    p.add_argument("--held-out", choices=("pass", "fail"), required=True)
    p.add_argument("--red-team", choices=("pass", "fail"), required=True)
    p.add_argument("--budget", type=int, default=60000)
    p.add_argument("--record-only", action="store_true", help="keep a promote gate on the candidate; a person releases it in the console")
    a = p.parse_args(argv)
    from synapse.evals.regate import graded_client  # lazy: regate imports this module
    report, change = promote(graded_client(a.agent, a.budget), a.agent, a.candidate, held_out=a.held_out == "pass",
                             red_team=a.red_team == "pass", record_only=a.record_only)
    print(f"decision: {report.decision}")
    for r in report.reasons:
        print(f"reason: {r}")
    print(f"commit subject: {change.message}" if change else "no state change")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
