"""python -m synapse.loop run --agent A [--budget N] [--root DIR] [--commit] [--rebaseline]
   python -m synapse.loop watch --agent A [--root DIR]

Prints the report path and the decision. Exit 0 finished, 2 stopped on budget or ungraded, 3 timed out."""
import argparse
import signal
import sys
from pathlib import Path

from synapse.evals.client import BudgetExceeded, ClaudeClient
from synapse.loop.gitops import commit_change
from synapse.loop.proposer import GepaProposer
from synapse.loop.run import LOOP_BUDGET_TOKENS, LOOP_TIMEOUT_S, RESULTS, loop_run, new_run_id, watch
from synapse.prompts.registry import PROMPTS_ROOT, load_registry


class LoopTimeout(Exception):
    pass


def _on_alarm(signum, frame):
    raise LoopTimeout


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
    a = ap.parse_args(argv)
    signal.signal(signal.SIGALRM, _on_alarm)
    try:
        signal.alarm(LOOP_TIMEOUT_S)
        client = ClaudeClient(getattr(a, "budget", LOOP_BUDGET_TOKENS))
        commit = commit_change if getattr(a, "commit", False) else (lambda c: None)
        if a.cmd == "run":
            run_id = new_run_id()
            rep = loop_run(client, a.agent, GepaProposer(client), root=a.root, run_id=run_id, commit=commit,
                           audit_dir=RESULTS / run_id / "audit", rebaseline=a.rebaseline)
            print(RESULTS / rep.run_id / "report.json")
            print(rep.decision)
            return 2 if rep.stopped else 0
        entry = load_registry(a.root, a.agent).agents[a.agent]
        active = next(k for k, v in entry.versions.items() if v.state == "active")
        verdict, _ = watch(client, a.agent, active, entry.versions[active].replaced, a.root,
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
