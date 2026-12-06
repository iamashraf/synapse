"""Per-call token ledger: counts by agent label, cache hits, cost against a budget. Never holds message text."""
import fcntl
import json
import logging
import math
import os
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from livekit.agents.metrics import LLMMetrics

from synapse import otel
from synapse.evals.client import MODEL


@dataclass(frozen=True)
class ModelPrice:
    """USD per million tokens."""
    input: float
    cache_read: float
    cache_write: float
    output: float


# Source: Anthropic's published pricing table, checked by the controller (cached 2026-10-06). Base prices are for
# prompts up to 100K tokens ($0.50 in / $2.50 out beyond); calls here stay far below that, so only the base tier is
# priced. Cache read is 0.1x input; cache write is 1.25x input (the 5-minute cache). A model without a row is "unpriced", never free.
PRICES: dict[str, ModelPrice] = {
    "claude-haiku-5-5": ModelPrice(input=0.10, cache_read=0.01, cache_write=0.125, output=0.50),
    "claude-sonnet-5-5": ModelPrice(input=2.0, cache_read=0.20, cache_write=2.50, output=10.0),
}


_CONFIGURED: dict[str, ModelPrice] = {}  # prices from the providers file (factory._register_price): "free" local models


def register_price(model: str, price) -> None:
    """A providers-file price for a model the table above does not list. The table wins; the first registration wins.
    shortcut: one price per model id per process; two entries with one model id and different prices would need a key per entry."""
    if model not in PRICES:
        _CONFIGURED.setdefault(model, ModelPrice(price.input, price.cache_read, price.cache_write, price.output))


def price_of(model: str) -> ModelPrice:
    """Raises KeyError for a model with no row and no configured price: unpriced is not free."""
    return PRICES[model] if model in PRICES else _CONFIGURED[model]


# The budget bounds ONE process's ledger (the agent worker, or the control service), not a whole call: the services
# each log their own summary, so a call's total is the sum of its usage_summary lines by call_id.
def _budget() -> float:
    raw = os.environ.get("CALL_COST_BUDGET_USD", "0.05")
    try:
        v = float(raw)
    except ValueError:
        raise ValueError(f"CALL_COST_BUDGET_USD must be a positive number, got {raw!r}") from None
    if not (math.isfinite(v) and v > 0):
        raise ValueError(f"CALL_COST_BUDGET_USD must be a positive number, got {raw!r}")
    return v


CALL_COST_BUDGET_USD: float = _budget()


@dataclass
class AgentUsage:
    requests: int = 0
    input: int = 0  # uncached input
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
    _models: dict[str, Counter] = field(default_factory=dict)  # agent -> model -> tokens by kind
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

    def record_llm_metrics(self, agent: str, m: LLMMetrics, model: str = MODEL) -> None:
        # the plugin sums uncached, cache-read and cache-creation input into prompt_tokens
        fresh = max(0, _n(m.prompt_tokens) - _n(m.prompt_cached_tokens) - _n(m.cache_creation_tokens))
        model = getattr(getattr(m, "metadata", None), "model_name", None) or model  # a failover request names its own model
        self.record(agent, input=fresh, cache_read=m.prompt_cached_tokens, cache_creation=m.cache_creation_tokens,
                    output=m.completion_tokens, model=model, cancelled=bool(m.cancelled))

    def record_sdk(self, agent: str, usage: Any, model: str = MODEL, seconds: float | None = None) -> None:
        g = lambda k: getattr(usage, k, 0) or 0  # noqa: E731
        self.record(agent, input=g("input_tokens"), cache_read=g("cache_read_input_tokens"),
                    cache_creation=g("cache_creation_input_tokens"), output=g("output_tokens"), model=model)
        # every SDK call passes here once (record_counts re-tallies, record_llm_metrics is livekit's, which emits its own)
        otel.genai(model, g("input_tokens") + g("cache_read_input_tokens") + g("cache_creation_input_tokens"),
                   g("output_tokens"), seconds)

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
                    os.replace(path, path + ".1")  # bound: at most two generations (~2x the cap); the console reads the current one only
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
                continue  # a torn or foreign line
    return {r: {**c, "hit_rate": hit_rate(c["input"], c["cache_read"], c["cache_creation"])} for r, c in out.items()}


if __name__ == "__main__":
    import sys
    for role, c in cache_report(sys.argv[1]).items():
        print(f"{role}: requests {c['requests']}, input {c['input']}, cache_read {c['cache_read']}, cache_creation {c['cache_creation']}, hit_rate {c['hit_rate']}")
