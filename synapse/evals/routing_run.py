"""Run the front_door routing cases through the real model, once per case, and print what each one routed to.

Offline in the sense that matters here: it publishes nothing and writes only the --out file the caller names. The model is
called through the evals client (the same one the gate uses), so the providers file, the cache marks and the usage ledger apply.
The request is the one the gate sends: the agent's composed instructions and its tool schemas, the case's turns, no temperature
(a Claude entry takes none, see providers.capabilities). It prints routes and counts, never keys."""
import argparse
import json
import shutil
import sys
import tempfile
import time
from collections.abc import Callable
from dataclasses import astuple, dataclass, replace
from pathlib import Path

from livekit.agents import llm

from synapse import usage
from synapse.evals.cases import Case, ExpectedCall, load_cases
from synapse.evals.client import BudgetExceeded, ClaudeClient, ClaudeUnavailable, Usage
from synapse.evals.harness import CutOff, ScriptError, converse
from synapse.evals.routing import routed_team
from synapse.studio.load_agent import load_agent
from synapse.studio.seed import SEED_ROOT

AGENT = "front_door"
TOKENS_PER_COST_CAP_USD = 4_000_000  # the client's token budget is a second bound, scaled from the cost cap
FLIP_WORD = {(False, True): "FIXED", (True, False): "BROKEN"}


@dataclass
class Row:
    id: str
    utterance: str
    chosen: str | None  # the transfer target; None: the model made no transfer
    expected: str | None
    status: str  # ok, error, skipped
    ms: int = 0
    tokens: int = 0
    cost: float = 0.0
    error: str = ""

    @property
    def passed(self) -> bool | None:
        return None if self.expected is None or self.status != "ok" else self.chosen == self.expected

    @property
    def verdict(self) -> str:
        if self.status != "ok":
            return self.status.upper()
        return "n/a" if self.expected is None else ("PASS" if self.passed else "FAIL")


def pick_cases(spec: str | None, cases: list[Case]) -> list[Case]:
    """'31-35,1' selects by the number a case id starts with; None selects all."""
    if not spec:
        return cases
    want: set[int] = set()
    for part in spec.split(","):
        lo, _, hi = part.partition("-")
        want.update(range(int(lo), int(hi or lo) + 1))
    return [c for c in cases if int(c.id.split("-")[0]) in want]


def adhoc(i: int, text: str) -> tuple[Case, str | None]:
    """'TEXT' or 'TEXT::team' as a case; the team is what the caller says it should route to."""
    utterance, _, team = text.partition("::")
    return Case.model_validate({
        "id": f"u{i}", "behaviour": None, "turns": [utterance.strip()], "tool_results": {"check_verification": "unverified"},
        "ends_turn": ["transfer"], "text_before_call": "none",  # the case schema wants an expected call; "?" is never compared
        "expect_call": ExpectedCall(name="transfer", arguments={"target": team.strip() or "?"})}), team.strip() or None


def front_door(seed_json: Path | None = None) -> tuple[str, list[dict]]:
    """(instructions, tool schemas) of the front_door agent, from the seed folder or with seed_json in place of its file."""
    with tempfile.TemporaryDirectory() as d:
        shutil.copytree(SEED_ROOT / "agent", Path(d) / "agent")
        if seed_json:
            shutil.copyfile(seed_json, Path(d) / "agent" / f"{AGENT}.json")
        agent = load_agent(AGENT, Path(d))()
        return agent.instructions, llm.ToolContext(agent.tools).parse_function_tools("anthropic", strict=True)


def run_variant(client: ClaudeClient, system: str, tools: list[dict], items: list[tuple[Case, str | None]],
                max_cost: float, spent: list[float]) -> list[Row]:
    """One call per case. spent[0] is the cost so far across variants; at max_cost the rest are skipped, not run."""
    rows = []
    for case, expected in items:
        row = Row(case.id, case.turns[0], None, expected, "ok")
        if spent[0] >= max_cost:
            row.status = "skipped"
        else:
            before = replace(client.usage.get(case.id, Usage()))
            t0 = time.perf_counter()
            try:
                row.chosen = routed_team(converse(client, case, system, tools).calls)
            except (BudgetExceeded, ClaudeUnavailable, ScriptError, CutOff) as e:  # counted, never fatal
                row.status, row.error = "error", type(e).__name__
            row.ms = round((time.perf_counter() - t0) * 1000)
            got = client.usage.get(case.id, Usage())
            d = Usage(*(a - b for a, b in zip(astuple(got), astuple(before))))
            row.tokens = d.input_tokens + d.output_tokens + d.cache_read_tokens + d.cache_creation_tokens
            row.cost = usage.sdk_cost_usd(type("U", (), {"input_tokens": d.input_tokens, "output_tokens": d.output_tokens,
                                                         "cache_read_input_tokens": d.cache_read_tokens,
                                                         "cache_creation_input_tokens": d.cache_creation_tokens}), client.model)
            spent[0] += row.cost
        rows.append(row)
    return rows


def counts(rows: list[Row]) -> dict[str, int]:
    ok = [r for r in rows if r.status == "ok"]
    return {"pass": sum(r.passed is True for r in ok), "fail": sum(r.passed is False and r.chosen is not None for r in ok),
            "no_route": sum(r.chosen is None for r in ok), "error": sum(r.status == "error" for r in rows),
            "skipped": sum(r.status == "skipped" for r in rows), "ungraded": sum(r.passed is None for r in ok)}


def print_rows(title: str, rows: list[Row]) -> None:
    print(f"== {title}")
    for r in rows:
        print(f"{r.id} | {r.utterance[:70]} | {r.chosen or 'none' if r.status == 'ok' else '-'} | {r.expected or '-'} | "
              f"{r.verdict}{' ' + r.error if r.error else ''} | {r.ms} ms | {r.tokens} tok")
    c = counts(rows)
    print(f"{title}: " + " ".join(f"{k} {v}" for k, v in c.items()) + f" | cost {sum(r.cost for r in rows):.4f} USD")


def flips(old: list[Row], new: list[Row]) -> list[dict]:
    """Cases whose route or verdict changed between the baseline and the current prompt."""
    out = []
    for o, n in zip(old, new):
        if o.status == n.status == "ok" and (o.chosen != n.chosen):
            out.append({"id": n.id, "old": o.chosen, "new": n.chosen, "expected": n.expected,
                        "change": FLIP_WORD.get((o.passed, n.passed), "CHANGED")})
    return out


def main(argv: list[str] | None = None, *, make_client: Callable[[int], ClaudeClient] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="routing_run", description=__doc__.split("\n\n")[0])
    ap.add_argument("--cases", help="case numbers, e.g. 31-35 or 1,5,31-35 (default: all)")
    ap.add_argument("--utterance", action="append", default=[], metavar="TEXT[::TEAM]",
                    help="an ad hoc caller line, with the team it should route to when you know it; repeatable")
    ap.add_argument("--baseline-prompt", type=Path, help="an older front_door.json: run it too and print the flips")
    ap.add_argument("--max-cost", type=float, default=1.0, help="USD; stop and skip the rest at this spend (default 1.0)")
    ap.add_argument("--case-cap", type=int, default=60, help="most cases per variant; more is refused (default 60)")
    ap.add_argument("--out", type=Path, help="write the results as JSON here; nothing else is written")
    a = ap.parse_args(argv)

    items: list[tuple[Case, str | None]] = []
    try:
        if a.cases or not a.utterance:
            items += [(c, c.expect_call.arguments["target"]) for c in pick_cases(a.cases, load_cases(AGENT, set_name="routing"))]
        items += [adhoc(i, t) for i, t in enumerate(a.utterance, 1)]
    except ValueError as e:
        print(f"refused: bad case selection ({type(e).__name__})", file=sys.stderr)
        return 2
    if not items:
        print("refused: no case selected", file=sys.stderr)
        return 2
    if len(items) > a.case_cap:
        print(f"refused: {len(items)} cases is over the case cap of {a.case_cap}; narrow --cases or raise --case-cap", file=sys.stderr)
        return 2
    try:  # both prompts are composed before any model call
        variants = [("current", *front_door())]
        if a.baseline_prompt:
            variants.insert(0, ("baseline", *front_door(a.baseline_prompt)))
        client = (make_client or (lambda budget: ClaudeClient(budget, role="voice")))(int(a.max_cost * TOKENS_PER_COST_CAP_USD) + 1)
        usage.price_of(client.model)
    except KeyError:
        print("refused: the model is unpriced, so --max-cost cannot be enforced", file=sys.stderr)
        return 2
    except (OSError, ValueError) as e:  # a pydantic error echoes the input, so only the type is shown
        print(f"refused: {type(e).__name__} while loading the prompt or the model", file=sys.stderr)
        return 2

    spent, results = [0.0], {}
    for name, system, tools in variants:
        results[name] = run_variant(client, system, tools, items, a.max_cost, spent)
        print_rows(name, results[name])
    table = flips(results["baseline"], results["current"]) if "baseline" in results else []
    if "baseline" in results:
        print("== flips (baseline -> current)" if table else "== flips: none")
        for f in table:
            print(f"{f['id']} | {f['old'] or 'none'} -> {f['new'] or 'none'} | expected {f['expected'] or '-'} | {f['change']}")
    if a.out:
        a.out.write_text(json.dumps({"model": client.model, "summary": {k: counts(v) for k, v in results.items()},
                                     "rows": {k: [vars(r) for r in v] for k, v in results.items()}, "flips": table}, indent=2))
    bad = counts(results["current"])
    return 1 if bad["fail"] + bad["no_route"] + bad["error"] else 0
