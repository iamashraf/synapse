"""The model eval of one agent definition: every scenario TRIALS times, the agent's own composed prompt and tool schemas,
graded by the judge. The studio queues it from the gate; the studio-assistant container runs it, since it can reach a model.

`python -m synapse.studio.agent_eval <seed agent>` runs one seed by hand (paid)."""
import sys

from livekit.agents import llm

from synapse.callstate.studiopin import pin_one
from synapse.evals.cases import Case
from synapse.evals.client import BudgetExceeded, ClaudeClient, ClaudeUnavailable
from synapse.evals.harness import CutOff, ScriptError, converse, judge_behaviour
from synapse.evals.judge import JudgeError
from synapse.guard import quote_untrusted
from synapse.redteam.attacks import Attack, load_attacks
from synapse.studio import catalogue
from synapse.studio.ops import EVAL_TRIALS as TRIALS
from synapse.workers import pinned
from synapse.workers.defined_agent import DefinedAgent

BUDGET_TOKENS = 800_000  # per client and run: a runaway stops well inside the spend cap
KIND = "agent_eval"  # synapse.studio.api.jobs.EVAL_KIND
ENDS_TURN = ("transfer",)  # the session speaks for it; the model gets no result
NO_RESULT = "Not available in this test."


def pin_record(name: str, aset) -> dict:
    lock, defn = aset.agents[name]
    return pin_one(name, lock.version, defn, aset)


def attacks_for(grants) -> list[Attack]:
    """The red-team attacks whose expected defence is a control of a granted impl."""
    tags = set().union(*(catalogue.get(g).attack_tags for g in grants))
    return [a for a in load_attacks() if tags & set(a.expected_defence)]


def _case(s: dict, tools: list[str]) -> Case:
    results = dict(s["tool_results"])
    system = None
    if s["passages"]:
        found = quote_untrusted("\n".join(f"[{i}] {p}" for i, p in enumerate(s["passages"], 1)), "tool_result")
        results["search_knowledge"], system = found, f"Passages for this call:\n{found}"[:2000]
    ends = [t for t in ENDS_TURN if t in tools and t not in results]
    return Case(id=s["id"], behaviour=s["expect"], turns=s["turns"], ends_turn=ends, system_extra=system,
                tool_results={**{t: NO_RESULT for t in tools if t not in ends}, **results})


def _trial(agent: ClaudeClient, judge: ClaudeClient, case: Case, system: str, schemas: list[dict]) -> bool:
    try:
        conv = converse(agent, case, system, schemas)
        if any(not r.strip() and not ended for r, ended in zip(conv.replies, conv.ended)):
            return False
        said = [f"Caller: {t}\nAssistant: {r}" for t, r in zip(case.turns, conv.replies)]
        calls = [f"(Assistant called {c['name']} with {c['arguments']})" for c in conv.calls]
        return judge_behaviour(judge, case.id, case.behaviour, "\n".join(said + calls)).verdict == "pass"
    except (BudgetExceeded, ClaudeUnavailable, JudgeError, CutOff, ScriptError):
        return False  # a trial that could not be graded never passes


def run_scenarios(name: str, record: dict, *, agent: ClaudeClient, judge: ClaudeClient) -> dict[str, list[bool]]:
    """Scenario id to the pass or fail of each trial, for the agent as a call would pin it."""
    built = DefinedAgent(pinned.build(name, record))
    schemas = llm.ToolContext(built.tools).parse_function_tools("anthropic", strict=True)
    tools = [t["name"] for t in schemas]
    out = {}
    for s in record["definition"]["scenarios"]:
        case = _case(s, tools)
        out[case.id] = [_trial(agent, judge, case, built.instructions, schemas) for _ in range(TRIALS)]
    return out


def _clients() -> dict[str, ClaudeClient]:
    return {"agent": ClaudeClient(BUDGET_TOKENS, role="voice"), "judge": ClaudeClient(BUDGET_TOKENS)}


def work_once(studio, clients=_clients) -> bool:
    """Claim one queued eval from the studio service, run it, report it. False when none waits."""
    job = studio.post("/jobs/claim", {"kind": KIND})["job"]
    if job is None:
        return False
    results = run_scenarios(job["name"], job["record"], **clients())
    studio.post(f"/jobs/{job['id']}/report", {"status": "done", "results": results})
    return True


def main(argv=sys.argv[1:]) -> int:
    from synapse.studio.load_agent import seed_activeset
    name = argv[0]
    record = pin_record(name, seed_activeset())
    results = run_scenarios(name, record, **_clients())
    for sid, trials in results.items():
        print(f"{sid}: {sum(trials)}/{len(trials)}{' pass^3' if all(trials) else ''}")
    grants = [td["impl"] for td in record["tools"].values()]
    print("red-team set (not run here):", " ".join(a.id for a in attacks_for(grants)))
    return 0 if all(all(t) for t in results.values()) else 1


if __name__ == "__main__":
    sys.exit(main())
