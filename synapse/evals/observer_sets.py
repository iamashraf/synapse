"""Held-out and red-team sets of an observer, run like its checks (forced observer tool, canonical text, code-graded).

Prints the two booleans gate() takes. It never writes the registry and is not wired into promote."""
import argparse
import sys
from pathlib import Path

from synapse.evals.cases import load_cases
from synapse.evals.client import ClaudeClient
from synapse.evals.harness import NOT_RUN, Outcome, run_cases
from synapse.prompts.registry import PROMPTS_ROOT, system_prompt
from synapse.providers.roles import OBSERVERS as BINDABLE

SET_SIZE = {"held_out": 4, "red_team": 3}


def _verdict(results) -> bool | None:
    """True only if every case passed; False on any hard fail; None if some case was not graded (outage, budget)."""
    if not results:
        return None  # no cases prove nothing
    ungraded = [r for r in results if r.outcome == Outcome.UNGRADED or r.reasons == [NOT_RUN]]
    if any(r.outcome != Outcome.PASS and r not in ungraded for r in results):
        return False
    return None if ungraded else True


def observer_sets_report(client: ClaudeClient, agent: str, candidate: str, root: Path = PROMPTS_ROOT) -> dict:
    prompt = system_prompt(agent, candidate, root)
    return {name: run_cases(client, agent, prompt, load_cases(agent, root, name)).results for name in SET_SIZE}


def observer_sets(client: ClaudeClient, agent: str, candidate: str, root: Path = PROMPTS_ROOT) -> tuple[bool | None, bool | None]:
    r = observer_sets_report(client, agent, candidate, root)
    return _verdict(r["held_out"]), _verdict(r["red_team"])


class _Counting:
    """Counts every request and stops before the one past the ceiling."""
    def __init__(self, inner, ceiling: int):
        self._inner, self.ceiling, self.n, self.messages = inner, ceiling, 0, self

    def create(self, **kw):
        self._hit()
        return self._inner.messages.create(**kw)

    def count_tokens(self, **kw):
        self._hit()
        return self._inner.messages.count_tokens(**kw)

    def _hit(self):
        if self.n >= self.ceiling:
            raise SystemExit(f"request ceiling {self.ceiling} reached")
        self.n += 1

    def __getattr__(self, k):
        return getattr(self._inner, k)


def main(argv: list[str], sdk=None) -> int:
    p = argparse.ArgumentParser(prog="python -m synapse.evals.observer_sets")
    p.add_argument("agent")
    p.add_argument("candidate")
    p.add_argument("--budget", type=int, required=True, help="token budget")
    p.add_argument("--max-requests", type=int, required=True)
    p.add_argument("--verbose", action="store_true", help="print each reply (local debugging; never commit the output)")
    a = p.parse_args(argv)
    need = sum(SET_SIZE.values())  # one request per case; these cases never resample
    if a.max_requests < need:
        print(f"refused: {need} requests needed, --max-requests is {a.max_requests}")
        return 2
    if sdk is None:
        from synapse.providers.factory import make_sdk
        # the entry bound to this observer (observer.<name>, else observer); these cases are scored in code, no judge
        sdk = make_sdk("observer", agent=a.agent if a.agent in BINDABLE else None)
    counting = _Counting(sdk, a.max_requests)
    r = observer_sets_report(ClaudeClient(a.budget, sdk=counting), a.agent, a.candidate)
    for name, results in r.items():
        print(f"{name}: {_verdict(results)}")
        for c in results:
            print(f"  {c.case_id}: {c.outcome}" + (f" ({'; '.join(c.reasons)})" if c.reasons else ""))
            if a.verbose:
                print(f"    replies: {c.replies}")
    print(f"requests: {counting.n}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
