"""Replay a recorded call against a candidate prompt or model, and diff it with the active version.

The recorded call is the staff detail JSON (`GET /staff/calls/{id}`): its masked transcript only. Its caller turns become
scripted `say` steps, masked again here, and the same steps are run twice in the simulator's sandbox (run_call: a fresh
in-process call-state app and bank per run): once for the active version, once for the candidate. The diff compares those
two sandbox runs, never the live call (which ran on live data and carries no tool calls, cost or first-token times). Reply
wording is not diffed: it varies between takes. The replay is open loop: later caller turns do not adapt to a candidate
that asks different questions. Every turn goes to the one specialist the record names (the call's current agent), even a
turn the caller said to the front door before the hand-off. Each variant spends from its own client's budget, so the
candidate is not the one starved by the active run. The report holds masked text, action names and numbers; the prompt
only by its hash, the seeded customer not at all."""
import asyncio
import hashlib
import json
import os
import statistics
from collections import Counter
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
import secrets
from datetime import UTC, datetime
from pathlib import Path

from livekit.agents import llm
from livekit.agents.metrics import LLMMetrics

from synapse.callstate.refusals import GUARD_LOCK
from synapse.callstate.transcript import mask
from synapse import specialists
from synapse.evals.client import BudgetExceeded, ClaudeClient, ClaudeUnavailable
from synapse.sim import runner as sim_runner
from synapse.sim.scenario import Expect, Keypad, Say, Scenario
from synapse.usage import UsageLedger

RESULTS = Path(__file__).resolve().parents[2] / "results" / "replay"
MAX_STEPS = Scenario.model_fields["steps"].metadata[-1].max_length  # the scenario's own caps, so the two cannot drift
MAX_TURN_CHARS = Say.model_fields["text"].metadata[-1].max_length
_LEDGER_LABEL = "replay"


@dataclass
class Source:
    """What is replayed from the recorded call: masked caller turns, and what was cut or dropped to fit a scenario."""
    call_id_tail: str  # the last 6 characters: enough to find the call, as the refusals view shows it
    agent: str
    turns: list[str]
    cut: list[int] = field(default_factory=list)  # turn indexes cut to MAX_TURN_CHARS
    dropped: int = 0  # turns past the step cap, not replayed
    verify: str | None = None  # the card kind verified on the seeded keypad first, if any (never the customer id)


@dataclass(frozen=True)
class Variant:
    name: str
    raw: str | None  # a version's raw prompt text; None runs the active version
    llm_factory: Callable[[], llm.LLM]
    client: ClaudeClient  # this variant's budget
    entry: str | None = None  # the providers entry the model comes from, for the report; None is the role's own


@dataclass
class Reading:
    """One sandbox run, as the diff sees it."""
    tool_calls: list[str]
    refusals: list[str]
    cost_usd: float | None  # None: a model with no price row (unpriced is not free)
    first_token_s: list[float]  # per model request that produced output
    replies: list[str]  # masked
    error: str | None  # the exception name when the run did not finish


def source_from(call: dict, agent: str | None = None) -> Source:
    """The caller turns of a staff detail record, masked again (the input is a file: it is not trusted to be masked)."""
    agent = agent or call.get("agent")
    if not agent:
        raise ValueError("the record names no agent: pass one")
    if agent not in specialists.names():  # the sandbox hands the call from the front door to this agent
        raise ValueError(f"replay runs a specialist ({', '.join(sorted(specialists.names()))}), not {agent!r}")
    turns, cut = [], []
    for line in call.get("transcript") or []:
        if line.get("who") != "caller" or not line.get("final", True):
            continue
        text = mask(str(line.get("text", ""))).strip()  # no call_id: a call id would advance that call's live cue state
        if not text:
            continue
        if len(text) > MAX_TURN_CHARS:
            cut.append(len(turns))
            text = text[:MAX_TURN_CHARS]  # cut after masking: a half number cannot leak
        turns.append(text)
    if not turns:
        raise ValueError("the record has no caller turns")
    return Source(str(call.get("id", ""))[-6:], agent, turns, cut)


def scenario_for(src: Source, verify: Keypad | None = None) -> tuple[Scenario, Source]:
    """The scenario that replays the turns, verifying on the seeded keypad first when asked. Turns past the step cap
    are dropped and counted in the returned Source."""
    room = MAX_STEPS - (verify is not None)
    steps: list = [verify] if verify else []
    steps += [Say(text=t) for t in src.turns[:room]]
    src.dropped = max(0, len(src.turns) - room)
    src.verify = verify.card if verify else None
    sc = Scenario(id="replay", agent=src.agent, persona="replayed caller", steps=steps, expect=Expect())
    return sc, src


def _refusals(audit: list[dict]) -> list[str]:
    """Action names only: no reasons, customer ids or text leave the audit rows."""
    out = []
    for row in audit:
        if (row.get("action"), row.get("outcome"), row.get("reason")) == GUARD_LOCK:
            out.append("guard_lock")
        elif row.get("outcome") == "refused":
            out.append(str(row.get("action")))
    return out


def _metered(factory: Callable[[], llm.LLM], ledger: UsageLedger, ttft: list[float]) -> Callable[[], llm.LLM]:
    """The variant's model, with each request's cost (cache split kept) and first-token time recorded."""
    def on_metrics(m) -> None:
        if isinstance(m, LLMMetrics):
            ledger.record_llm_metrics(_LEDGER_LABEL, m, model="unknown")  # the request's own model name wins; unknown is unpriced
            if m.ttft >= 0:  # -1: the request produced no output; never counted as instant
                ttft.append(m.ttft)

    def make() -> llm.LLM:
        model = factory()
        model.on("metrics_collected", on_metrics)
        return model
    return make


def _cost(ledger: UsageLedger) -> float | None:
    try:
        return ledger.cost_usd()
    except KeyError:
        return None


def run_variant(scenario: Scenario, v: Variant, audit_dir: Path) -> Reading:
    ledger, ttft = UsageLedger(), []
    try:
        rec = asyncio.run(sim_runner.run_call(v.client, scenario, v.raw, audit_dir / v.name,
                                              llm_factory=_metered(v.llm_factory, ledger, ttft)))
    except (ClaudeUnavailable, BudgetExceeded, TimeoutError) as e:  # an outage or the budget: no reading, never a diff
        return Reading([], [], _cost(ledger), ttft, [], type(e).__name__)
    return Reading(rec.tool_calls, _refusals(rec.audit), _cost(ledger), ttft, [mask(r) for r in rec.replies], None)


def _minus(a: list[str], b: list[str]) -> list[str]:
    return sorted((Counter(a) - Counter(b)).elements())


def _ttft_stats(xs: list[float]) -> dict:
    return {"requests": len(xs), "p50": statistics.median(xs) if xs else None, "max": max(xs) if xs else None}


def diff(active: Reading, cand: Reading) -> dict:
    """Candidate against active. Request counts differ between runs, so first token is compared as aggregates."""
    return {"tool_calls": {"added": _minus(cand.tool_calls, active.tool_calls), "removed": _minus(active.tool_calls, cand.tool_calls)},
            "refusals": {"added": _minus(cand.refusals, active.refusals), "removed": _minus(active.refusals, cand.refusals)},
            "cost_usd": None if active.cost_usd is None or cand.cost_usd is None else cand.cost_usd - active.cost_usd,
            "first_token_s": {"active": _ttft_stats(active.first_token_s), "candidate": _ttft_stats(cand.first_token_s)}}


def new_replay_id() -> str:
    return datetime.now(UTC).strftime("replay-%Y%m%dT%H%M%SZ-") + secrets.token_hex(3)  # two replays in one second never share a directory


def _write_private(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(text)


def _variant_report(v: Variant, r: Reading) -> dict:
    sha = hashlib.sha256(v.raw.encode()).hexdigest() if v.raw is not None else None
    return {"prompt_sha256": sha, "entry": v.entry, **asdict(r)}


def replay(src: Source, active: Variant, candidate: Variant, *, verify: Keypad | None = None,
           results_dir: Path = RESULTS, replay_id: str | None = None) -> dict:
    """Run both variants on the same turns, write results_dir/<id>/report.json (mode 0600) and return the report.
    A candidate prompt that does not compose raises ValueError before any run spends a token."""
    for v in (active, candidate):
        if v.raw is not None:
            sim_runner.compose_prompt(src.agent, v.raw)
    replay_id = replay_id or new_replay_id()
    run_dir = results_dir / replay_id
    scenario, src = scenario_for(src, verify)
    a = run_variant(scenario, active, run_dir / "audit")
    c = run_variant(scenario, candidate, run_dir / "audit")
    report = {"replay_id": replay_id, "source": asdict(src), "active": _variant_report(active, a),
              "candidate": _variant_report(candidate, c), "diff": None if a.error or c.error else diff(a, c)}
    _write_private(run_dir / "report.json", json.dumps(report, indent=2))
    return report
