"""python -m synapse.loop run --agent A [--budget N] [--root DIR] [--commit] [--rebaseline]
   python -m synapse.loop watch --agent A [--root DIR]
   python -m synapse.loop propose --agent A --findings FILE [--budget N]

`propose` is for a studio agent (run it where studio-assistant runs): FILE holds one call finding per line, and the
studio stores the rewrite as a gated candidate that a person releases or rejects in the console.

Prints the report path and the decision. `run` stops at candidate: a person promotes with synapse.evals.promote.
The judge is another providers entry than the agent under test (refused otherwise), and the rewrite runs on the
optimiser role. Exit 0 finished, 2 stopped on budget, ungraded or refused, 3 timed out."""
import argparse
import os
import signal
import sys
from pathlib import Path

import httpx

from synapse.evals.client import BudgetExceeded, ClaudeClient, ClaudeUnavailable
from synapse.evals.regate import Refused, build_client
from synapse.studio import improve as studio_agent
from synapse.loop.gitops import commit_change
from synapse.loop.proposer import GepaProposer
from synapse.loop.run import LOOP_BUDGET_TOKENS, LOOP_TIMEOUT_S, RESULTS, LoopTimeout, loop_run, new_run_id, watch
from synapse.prompts.registry import PROMPTS_ROOT, load_registry
from synapse.providers.config import ConfigError, load_config
from synapse.providers.registry import Providers
from synapse.providers.roles import subject_for
from synapse.studio.assistant.__main__ import build_studio


def _on_alarm(signum, frame):
    raise LoopTimeout


def _client(agent: str, budget: int):
    """Subject on the agent's own entry, judge on eval.judge's: a model does not grade itself (regate's rule)."""
    reg = Providers(load_config())
    return build_client(reg, subject_for(agent, reg.cfg), budget)


def _propose(a) -> int:
    findings = [line.strip() for line in a.findings.read_text().splitlines() if line.strip()]
    if not findings:
        print("refused: no findings", file=sys.stderr)
        return 2
    try:
        out = studio_agent.run(build_studio(os.environ), ClaudeClient(a.budget, role="optimiser"), a.agent, findings)
    except (httpx.HTTPError, ValueError, BudgetExceeded, ClaudeUnavailable, ConfigError) as e:
        print(f"refused: {type(e).__name__}: {e}", file=sys.stderr)
        return 2
    print(f"{a.agent} {out['version']}: {out['state']}, gate {out['gate']}")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="synapse.loop")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("run", "watch"):
        p = sub.add_parser(name)
        p.add_argument("--agent", required=True)
        p.add_argument("--root", type=Path, default=PROMPTS_ROOT)
        if name == "run":
            p.add_argument("--budget", type=int, default=LOOP_BUDGET_TOKENS)
            p.add_argument("--commit", action="store_true")
            p.add_argument("--rebaseline", action="store_true")
    p = sub.add_parser("propose")
    p.add_argument("--agent", required=True)
    p.add_argument("--findings", type=Path, required=True)
    p.add_argument("--budget", type=int, default=LOOP_BUDGET_TOKENS)
    a = ap.parse_args(argv)
    signal.signal(signal.SIGALRM, _on_alarm)
    try:
        signal.alarm(LOOP_TIMEOUT_S)
        if a.cmd == "propose":
            return _propose(a)
        budget = getattr(a, "budget", LOOP_BUDGET_TOKENS)
        reflect = budget // 3 if a.cmd == "run" else 0  # one --budget for the run: the reflector's share comes out of it
        try:
            client = _client(a.agent, budget - reflect)
        except (Refused, ConfigError) as e:
            print(f"refused: {e}", file=sys.stderr)
            return 2
        commit = commit_change if getattr(a, "commit", False) else (lambda c: None)
        if a.cmd == "run":
            run_id = new_run_id()
            rep = loop_run(client, a.agent, GepaProposer(client, reflector=ClaudeClient(reflect, role="optimiser")), root=a.root, run_id=run_id, commit=commit,
                           audit_dir=RESULTS / run_id / "audit", rebaseline=a.rebaseline)
            print(RESULTS / rep.run_id / "report.json")
            print(rep.decision)
            return 2 if rep.stopped else 0
        entry = load_registry(a.root, a.agent).agents[a.agent]
        active = next(k for k, v in entry.versions.items() if v.state == "active")
        replaced = entry.versions[active].replaced
        if replaced is None or "watch" not in entry.versions[replaced].scores:
            print(f"refused: {a.agent} {active} has no replaced version with a watch score to compare against", file=sys.stderr)
            return 2
        verdict, _ = watch(client, a.agent, active, replaced, a.root,
                           audit_dir=RESULTS / "watch" / "audit", commit=commit)
        print(verdict)
        return 2 if verdict == "ungraded" else 0
    except LoopTimeout:
        return 3
    except BudgetExceeded:
        return 2
    finally:
        signal.alarm(0)


if __name__ == "__main__":
    sys.exit(main())
