"""Per-call token ledger: counts by agent label, cache hits, cost against a budget. Never holds message text.
Also the per-request UsageEvent every model call emits (counts and ids only) and the scope it is emitted under."""
import contextvars
import dataclasses
import fcntl
import json
import logging
import os
from collections import Counter
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import StrEnum
from typing import Any, Literal

from livekit.agents.metrics import LLMMetrics

from synapse import otel
from synapse.envcfg import env_setting
from synapse.evals.client import MODEL

log = logging.getLogger("synapse.usage")


@dataclass(frozen=True)
class ModelPrice:
    """USD per million tokens."""
    input: float
    cache_read: float
    cache_write: float
    output: float


PRICES: dict[str, ModelPrice] = {
    "claude-haiku-5-5": ModelPrice(input=0.10, cache_read=0.01, cache_write=0.125, output=0.50),
    "claude-sonnet-5-5": ModelPrice(input=2.0, cache_read=0.20, cache_write=2.50, output=10.0),
}


_CONFIGURED: dict[str, ModelPrice] = {}


def register_price(model: str, price) -> None:
    """A providers-file price. It wins over PRICES, which stays the fallback for an entry that says "builtin". The first
    registration wins; one log line when it differs from the table."""
    new = ModelPrice(price.input, price.cache_read, price.cache_write, price.output)
    if _CONFIGURED.setdefault(model, new) is new and model in PRICES and PRICES[model] != new:
        log.warning("price for %s in the providers file differs from the built-in table: the file is used", model)


def price_of(model: str) -> ModelPrice:
    """Raises KeyError for a model with no row and no configured price: unpriced is not free."""
    return _CONFIGURED[model] if model in _CONFIGURED else PRICES[model]


def sdk_cost_usd(usage: Any, model: str = MODEL) -> float:
    """The cost of one SDK reply's usage alone, so a caller that shares a ledger with other threads reads its own spend.
    Raises KeyError for an unpriced model."""
    g = lambda k: getattr(usage, k, 0) or 0  # noqa: E731
    p = price_of(model)
    return (g("input_tokens") * p.input + g("cache_read_input_tokens") * p.cache_read
            + g("cache_creation_input_tokens") * p.cache_write + g("output_tokens") * p.output) / 1_000_000


class ExecMode(StrEnum):
    LIVE = "live"
    SANDBOX = "sandbox"


@dataclass(frozen=True)
class UsageScope:
    mode: ExecMode
    service: str
    call_id: str | None = None
    run_id: str | None = None
    turn: int | None = None


# A process that never declares itself is SANDBOX, so a new entry point fails safe. Threads do not inherit a contextvar,
# so the declared scope is the process default and a contextvar overrides it for one call or run.
_PROCESS = UsageScope(ExecMode.SANDBOX, "unknown")
_SCOPE: contextvars.ContextVar[UsageScope | None] = contextvars.ContextVar("usage_scope", default=None)


def declare_process(mode: ExecMode, service: str) -> None:
    """Once, at process entry: the live services say LIVE."""
    global _PROCESS
    _PROCESS = UsageScope(mode, service)


def current_scope() -> UsageScope:
    return _SCOPE.get() or _PROCESS


def bind_scope(**changes: str | int | None) -> contextvars.Token:
    """The current scope with call_id or run_id (or others) replaced, for this context and the tasks it creates after.
    A job entrypoint binds its call id once and never resets."""
    return _SCOPE.set(dataclasses.replace(current_scope(), **changes))


@contextmanager
def scoped(**changes: str | int | None) -> Iterator[None]:
    token = bind_scope(**changes)
    try:
        yield
    finally:
        _SCOPE.reset(token)


def in_scope(scope: UsageScope, fn: Callable[..., Any], *args: Any, **kw: Any) -> Any:
    """Run fn under `scope` in a copy of the context: for a thread body, which does not inherit the caller's scope."""
    def run() -> Any:
        _SCOPE.set(scope)
        return fn(*args, **kw)
    return contextvars.copy_context().run(run)


@dataclass(frozen=True)
class UsageEvent:
    """One model request. Counts, ids and names only, never text."""
    at: str
    role: str
    entry: str
    model: str
    kind: str
    mode: ExecMode
    service: str
    call_id: str | None
    run_id: str | None
    input: int
    cache_read: int
    cache_write: int
    output: int
    cost_micro: int | None  # None: unpriced
    seconds: float | None
    ttft_s: float | None
    batch: bool
    outcome: Literal["ok", "error", "estimated"]
    tool_use: bool
    turn: int | None
    prefix_sha: str | None


def event_of(*, role: str, entry: str, model: str, kind: str, input: int, cache_read: int, cache_write: int, output: int,
             seconds: float | None = None, ttft_s: float | None = None, batch: bool = False, outcome: str = "ok",
             tool_use: bool = False, turn: int | None = None, prefix_sha: str | None = None) -> UsageEvent:
    """The one constructor: scope, time and cost are filled here. An unpriced model has no cost (not free)."""
    s = current_scope()
    try:
        p = price_of(model)
        cost: int | None = round(input * p.input + cache_read * p.cache_read + cache_write * p.cache_write + output * p.output)
    except KeyError:
        cost = None
    return UsageEvent(at=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), role=role, entry=entry, model=model,
                      kind=kind, mode=s.mode, service=s.service, call_id=s.call_id, run_id=s.run_id, input=input,
                      cache_read=cache_read, cache_write=cache_write, output=output, cost_micro=cost, seconds=seconds,
                      ttft_s=ttft_s, batch=batch, outcome=outcome, tool_use=tool_use, turn=turn if turn is not None else s.turn, prefix_sha=prefix_sha)  # type: ignore[arg-type]


def event_json(e: UsageEvent) -> dict:
    return {**dataclasses.asdict(e), "mode": e.mode.value}


_SINKS: list[Callable[[UsageEvent], None]] = []


def add_sink(sink: Callable[[UsageEvent], None]) -> None:
    _SINKS.append(sink)


def _store_sink(e: UsageEvent) -> None:
    from synapse.usage_store import record  # lazy: the store imports this module
    record(e)


def emit(e: UsageEvent) -> None:
    """To the log, the durable ledger (USAGE_DB) and every sink. Never raises: a failing sink must not fail a model request."""
    log.info("usage_event %s", json.dumps(event_json(e)))
    if e.outcome in ("ok", "estimated") and e.cost_micro is not None:
        otel.count(__name__, "synapse.cost", e.cost_micro, {"synapse.role": e.role, "gen_ai.request.model": e.model},
                   unit="{micro_usd}")
    for sink in (*_SINKS, _store_sink):
        try:
            sink(e)
        except Exception as err:  # the type only
            log.warning("usage sink failed: %s", type(err).__name__)


# The budget bounds ONE process's ledger (the agent worker, or the control service), not a whole call: the services
# each log their own summary, so a call's total is the sum of its usage_summary lines by call_id.
CALL_COST_BUDGET_USD: float = env_setting("CALL_COST_BUDGET_USD", "0.05", float, 0)


@dataclass
class AgentUsage:
    requests: int = 0
    input: int = 0
    cache_read: int = 0
    cache_creation: int = 0
    output: int = 0
    peak_input: int = 0
    cancelled: int = 0

    @property
    def total_input(self) -> int:
        return self.input + self.cache_read + self.cache_creation

    @property
    def hit_rate(self) -> float:
        return self.cache_read / self.total_input if self.total_input else 0.0


def _n(v: Any) -> int:
    return v if isinstance(v, int) and v > 0 else 0


@dataclass
class UsageLedger:
    _agents: dict[str, AgentUsage] = field(default_factory=dict)
    _models: dict[str, Counter] = field(default_factory=dict)
    _last: dict[str, int] = field(default_factory=dict)
    counters: Counter = field(default_factory=Counter)

    def record(self, agent: str, *, input: int, cache_read: int = 0, cache_creation: int = 0, output: int = 0,
               model: str = MODEL, cancelled: bool = False) -> None:
        input, cache_read, cache_creation, output = _n(input), _n(cache_read), _n(cache_creation), _n(output)
        a = self._agents.setdefault(agent, AgentUsage())
        a.requests += 1
        a.input += input
        a.cache_read += cache_read
        a.cache_creation += cache_creation
        a.output += output
        a.cancelled += cancelled
        total = input + cache_read + cache_creation
        a.peak_input = max(a.peak_input, total)
        self._last[agent] = total
        m = self._models.setdefault(agent, {}).setdefault(model, Counter())
        m.update(input=input, cache_read=cache_read, cache_creation=cache_creation, output=output)

    def record_llm_metrics(self, agent: str, m: LLMMetrics, model: str = MODEL, *, role: str | None = None,
                           run_id: str | None = None, entry: str = "", prefix_sha: str | None = None) -> None:
        """The livekit path's one adapter: the ledger row and the UsageEvent (with ttft). `role` is the provider role
        (default: the ledger label); `run_id` replaces a case id used as a label."""
        fresh = max(0, _n(m.prompt_tokens) - _n(m.prompt_cached_tokens) - _n(m.cache_creation_tokens))
        model = getattr(getattr(m, "metadata", None), "model_name", None) or model
        self.record(agent, input=fresh, cache_read=m.prompt_cached_tokens, cache_creation=m.cache_creation_tokens,
                    output=m.completion_tokens, model=model, cancelled=bool(m.cancelled))
        with scoped(**({"run_id": run_id} if run_id else {})):
            emit(event_of(role=role or agent, entry=entry, model=model, kind="livekit", input=fresh,
                          cache_read=_n(m.prompt_cached_tokens), cache_write=_n(m.cache_creation_tokens),
                          output=_n(m.completion_tokens), seconds=getattr(m, "duration", None), ttft_s=ttft if (ttft := getattr(m, "ttft", -1)) >= 0 else None, prefix_sha=prefix_sha))

    def record_sdk(self, agent: str, usage: Any, model: str = MODEL) -> None:
        g = lambda k: getattr(usage, k, 0) or 0  # noqa: E731
        self.record(agent, input=g("input_tokens"), cache_read=g("cache_read_input_tokens"),
                    cache_creation=g("cache_creation_input_tokens"), output=g("output_tokens"), model=model)

    def record_counts(self, agent: str, u: Any, model: str = MODEL) -> None:
        """An observer's Usage (input_tokens, output_tokens, cache_read_tokens, cache_creation_tokens)."""
        self.record(agent, input=u.input_tokens, cache_read=u.cache_read_tokens, cache_creation=u.cache_creation_tokens,
                    output=u.output_tokens, model=model)

    def last_input(self, agent: str) -> int:
        return self._last.get(agent, 0)

    def agents(self) -> dict[str, AgentUsage]:
        return dict(self._agents)

    def total(self) -> AgentUsage:
        t = AgentUsage()
        for a in self._agents.values():
            t.requests += a.requests
            t.input += a.input
            t.cache_read += a.cache_read
            t.cache_creation += a.cache_creation
            t.output += a.output
            t.cancelled += a.cancelled
            t.peak_input = max(t.peak_input, a.peak_input)
        return t

    def cost_usd(self, agent: str | None = None) -> float:
        """Raises KeyError for a model with no price row: unpriced is not free."""
        names = [agent] if agent is not None else list(self._models)
        cost = 0.0
        for name in names:
            for model, c in self._models.get(name, {}).items():
                p = price_of(model)
                cost += (c["input"] * p.input + c["cache_read"] * p.cache_read
                         + c["cache_creation"] * p.cache_write + c["output"] * p.output) / 1_000_000
        return cost

    def over_budget(self, budget: float | None = None) -> bool:
        """A priced cost past the budget. Unpriced is not counted here: the summary flags it, enforcing it would hand
        every call on an unpriced model to a person."""
        try:
            return self.cost_usd() > (CALL_COST_BUDGET_USD if budget is None else budget)
        except KeyError:
            return False

    def count(self, name: str) -> None:
        self.counters[name] += 1

    def summary(self, budget_usd: float | None = None, framework: dict | None = None) -> dict:
        budget = CALL_COST_BUDGET_USD if budget_usd is None else budget_usd

        def row(u: AgentUsage, agent: str | None) -> dict:
            try:
                cost: float | None = self.cost_usd(agent)
            except KeyError:
                cost = None
            return {"requests": u.requests, "input": u.input, "cache_read": u.cache_read,
                    "cache_creation": u.cache_creation, "output": u.output, "peak_input": u.peak_input,
                    "cancelled": u.cancelled, "hit_rate": round(u.hit_rate, 4), "cost_usd": cost}

        total = row(self.total(), None)
        cost = total["cost_usd"]
        return {"event": "usage_summary", "agents": {k: row(v, k) for k, v in self._agents.items()},
                "total": total, "framework": framework, "cost_usd": cost, "budget_usd": budget,
                "exceeded": cost is None or cost > budget, "counters": dict(self.counters)}


USAGE_FILE_MAX_BYTES = 5_000_000


def log_usage_summary(ledger: UsageLedger, call_id: str, framework: dict | None, log: logging.Logger, *,
                      service: str) -> dict:
    """`service` names the process (agent worker, control): the console counts a role once per call+service.
    With USAGE_SUMMARY_FILE set the line is also appended there, which is what the console cost routes read."""
    s = ledger.summary(framework=framework)
    payload = {"event": s["event"], "call_id": call_id, "service": service,
               "at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), **{k: v for k, v in s.items() if k != "event"}}
    line = json.dumps(payload)
    log.info(line)
    if path := os.environ.get("USAGE_SUMMARY_FILE"):
        try:
            # one writer at a time across processes: two rotating at once lose a generation or a line
            with open(path + ".lock", "a") as lk:
                fcntl.flock(lk, fcntl.LOCK_EX)
                if os.path.exists(path) and os.path.getsize(path) > USAGE_FILE_MAX_BYTES:
                    os.replace(path, path + ".1")
                with open(path, "a", encoding="utf-8") as f:
                    f.write(line + "\n")
        except OSError as e:
            log.warning("usage file unavailable: %s", type(e).__name__)
    return payload


def hit_rate(input: int, cache_read: int, cache_creation: int) -> float:
    """cache_read / all input tokens, 0.0 when there were none. The one definition cache_report and the console cost API share."""
    return round(cache_read / t, 4) if (t := input + cache_read + cache_creation) else 0.0


def cache_report(path: str) -> dict[str, dict]:
    """Cache hit rate per role from the usage_summary lines in `path` (USAGE_SUMMARY_FILE): cache_read / all input.
    python -m synapse.usage <file> prints it. A role at 0 with requests > 0 is not caching (prefix under the
    model's minimum, an unstable prefix, or caching off for the role in deploy/providers.toml)."""
    out: dict[str, Counter] = {}
    with open(path, encoding="utf-8") as f:
        for line in f:
            try:
                d = json.loads(line)
                if d["event"] != "usage_summary":
                    continue
                for role, u in d["agents"].items():
                    out.setdefault(role, Counter()).update({k: _n(u.get(k)) for k in ("requests", "input", "cache_read", "cache_creation")})
            except (ValueError, KeyError, TypeError, AttributeError):
                continue
    return {r: {**c, "hit_rate": hit_rate(c["input"], c["cache_read"], c["cache_creation"])} for r, c in out.items()}


if __name__ == "__main__":
    import sys
    for role, c in cache_report(sys.argv[1]).items():
        print(f"{role}: requests {c['requests']}, input {c['input']}, cache_read {c['cache_read']}, cache_creation {c['cache_creation']}, hit_rate {c['hit_rate']}")
