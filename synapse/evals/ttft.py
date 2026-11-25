"""Time to first token of the voice model, per settings variant. Pure parts (plan, cap, timing, summary, file) live here;
scripts/measure_first_token.py is the CLI. The client is injected, so tests never build the login client."""
import asyncio
import json
import math
import os
import random
import statistics
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from synapse.providers.config import RoleBinding, load_config
from synapse.providers.registry import Providers, Resolved
from synapse.usage import PRICES

MAX_TOKENS = 1024  # the worker's voice call (livekit plugin max_tokens in factory._livekit_one)
WAIT_S = 60.0
EST_IN, EST_OUT = 1200, 60  # tokens per request, for the dry-run cost estimate only

# Hand-written, synthetic. One per round: every variant gets the same utterance in a round (paired comparison).
UTTERANCES = ["Hi, I think I lost my debit card.", "Can you tell me my balance?", "What's the weather like today?",
              "Thank you, that's all.", "Someone took my wallet on the train.", "I want to freeze my credit card.",
              "Can I talk to a person?", "How do I change my address?", "Hello? Is anyone there?",
              "I got a charge I don't recognise."]


@dataclass(frozen=True)
class Variant:
    agent: str
    settings: dict  # RoleBinding fields (thinking, effort, caching); retries=0 is always added
    # caching "static" marks system and last tool. The livekit plugin's "ephemeral" marks the same two blocks (llm.py:265-270)
    # and a user message only after an assistant one (llm.py:272-284), so on this single-message request they are identical.


_OFF = {"thinking": "disabled", "effort": "low"}
VARIANTS: dict[str, Variant] = {
    "baseline": Variant("front_door", {}),
    "baseline_cache": Variant("front_door", {"caching": "static"}),
    "effort_low": Variant("front_door", {"effort": "low"}),
    "think_off_low": Variant("front_door", _OFF),
    "think_off_low_cache": Variant("front_door", {**_OFF, "caching": "static"}),
    "think_off_low_cache_lc": Variant("lost_card", {**_OFF, "caching": "static"}),
    "think_off_low_lc": Variant("lost_card", _OFF),  # optional: isolates agent from cache in the lost_card pair
}
DEFAULT_VARIANTS = ["baseline", "baseline_cache", "effort_low", "think_off_low", "think_off_low_cache",
                    "think_off_low_cache_lc"]


def parse_variants(spec: str | None, rounds: int) -> dict[str, int]:
    """'a,b=5' -> {a: rounds, b: 5}. Unknown names are refused."""
    out = {}
    for item in (spec.split(",") if spec else DEFAULT_VARIANTS):
        name, _, n = item.strip().partition("=")
        if name not in VARIANTS:
            raise ValueError(f"unknown variant {name!r}; known: {', '.join(VARIANTS)}")
        out[name] = int(n) if n else rounds
    return out


def make_plan(counts: dict[str, int], seed: int = 1) -> list[tuple[int, str]]:
    """(round, variant) pairs: each round holds every variant that still has samples left, in a seeded shuffled order."""
    rng, plan = random.Random(seed), []
    for r in range(max(counts.values(), default=0)):
        names = [n for n, c in counts.items() if c > r]
        rng.shuffle(names)
        plan += [(r, n) for n in names]
    return plan


class CapReached(Exception):
    pass


class Counter:
    """The one request counter. take() runs before every request (the client's request hook calls it)."""

    def __init__(self, cap: int):
        self.cap, self.n = cap, 0

    def take(self) -> None:
        if self.n >= self.cap:
            raise CapReached(f"request cap {self.cap} reached")
        self.n += 1

    @property
    def left(self) -> int:
        return self.cap - self.n


def check_plan(plan: list, cap: int) -> None:
    if cap < len(plan):
        raise ValueError(f"cap {cap} is below the {len(plan)} planned requests; raise --cap or cut the plan")


def role_binding(v: Variant) -> RoleBinding:
    return RoleBinding(**v.settings, retries=0)  # retries 0: the request count is exact


def voice_model() -> str:
    """The model the voice role resolves to in deploy/providers.toml (the price table is keyed by it)."""
    return Providers(load_config()).resolve("voice").model


def make_registry(variant: Variant) -> Providers:
    """deploy/providers.toml in memory with [roles.voice] set to the variant. Nothing is written; the login is used."""
    cfg = load_config()
    return Providers(cfg.model_copy(update={"roles": {**cfg.roles, "voice": role_binding(variant)}}))


def resolve(variant: Variant) -> Resolved:
    return make_registry(variant).resolve("voice", variant.agent)


def pctl(values: list[float], p: float) -> float | None:
    """Nearest rank: the value at sorted index ceil(p/100 * n) - 1."""
    if not values:
        return None
    s = sorted(values)
    return s[max(math.ceil(p / 100 * len(s)) - 1, 0)]


def _ev(e, *path):
    for k in path:
        e = getattr(e, k, None)
    return e


async def run_sample(client, v: Variant, text: str, system: str, tools: list, clock=time.perf_counter) -> dict:
    """One streaming request. Times are seconds from the moment the request was sent. Reply text is counted, never kept."""
    s: dict = {"t_request_sent": clock(), "ttft_event": None, "ttft_text": None, "ttft_tool": None, "text_chars": 0}
    t0 = s["t_request_sent"]
    async with client.stream(max_tokens=MAX_TOKENS, system=system, tools=tools,
                             messages=[{"role": "user", "content": text}]) as stream:
        async for e in stream:
            now = clock() - t0
            if s["ttft_event"] is None:
                s["ttft_event"] = now
            kind = _ev(e, "type")
            if kind == "content_block_delta" and _ev(e, "delta", "type") == "text_delta":
                s["ttft_text"] = now if s["ttft_text"] is None else s["ttft_text"]
                s["text_chars"] += len(_ev(e, "delta", "text") or "")
            elif kind == "content_block_start" and _ev(e, "content_block", "type") == "tool_use" and s["ttft_tool"] is None:
                s["ttft_tool"] = now
        final = await stream.get_final_message()
    s["total"] = clock() - t0
    s["ttft_first_token"] = min((t for t in (s["ttft_text"], s["ttft_tool"]) if t is not None), default=None)
    u = final.usage
    s.update({k: getattr(u, k, None) or 0 for k in
              ("input_tokens", "output_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")})
    return s


def transient(e: Exception) -> bool:
    """503, a timeout, or a credential-validation failure: worth one wait and one retry."""
    return (getattr(e, "status_code", None) == 503 or isinstance(e, TimeoutError) or "timeout" in type(e).__name__.lower()
            or "credential validation failed" in str(e).lower())


def _scrub(e: Exception) -> str:
    return type(e).__name__ + (f" [status {s}]" if (s := getattr(e, "status_code", None)) else "")  # never the text


async def run_plan(plan, build, counter: Counter, *, systems: dict, tools: dict, sleep=asyncio.sleep,
                   clock=time.perf_counter, log=print) -> tuple[list[dict], str | None]:
    """Runs the plan. build(name, counter) returns the client (one per variant; the first request of each is cold).
    Returns (samples, stop reason or None). Stops cleanly at the cap; one 60 s wait and one retry on a transient error."""
    clients, warm, samples = {}, set(), []
    for r, name in plan:
        v = VARIANTS[name]
        if counter.left <= 0:
            return samples, f"cap {counter.cap} reached"
        if name not in clients:
            clients[name] = build(name, counter)
        client = clients[name]
        for attempt in (0, 1):
            if counter.left <= 0:
                return samples, f"cap {counter.cap} reached"
            rec = {"variant": name, "agent": v.agent, "round": r, "cold": name not in warm, "attempt": attempt}
            try:
                rec.update(await run_sample(client, v, UTTERANCES[r % len(UTTERANCES)], systems[v.agent], tools[v.agent], clock))
                warm.add(name)
                samples.append(rec)
                break
            except Exception as e:  # noqa: BLE001 - any failure is a sample, scrubbed to class and status
                rec["error"] = _scrub(e)
                samples.append(rec)
                if not transient(e):
                    break  # recorded as a failed sample; the plan goes on while under the cap
                if attempt == 1:
                    return samples, f"transient error twice on {name}: {rec['error']}"
                log(f"transient error on {name} ({rec['error']}); waiting {WAIT_S:.0f} s once")
                await sleep(WAIT_S)
    return samples, None


def cost_usd(s: dict) -> float:
    p = PRICES[voice_model()]
    return (s["input_tokens"] * p.input + s["cache_read_input_tokens"] * p.cache_read
            + s["cache_creation_input_tokens"] * p.cache_write + s["output_tokens"] * p.output) / 1e6


def summarise(samples: list[dict]) -> dict:
    out: dict = {}
    for name in dict.fromkeys(s["variant"] for s in samples):
        mine = [s for s in samples if s["variant"] == name]
        ok = [s for s in mine if "error" not in s]
        ft = lambda rows: [s["ttft_first_token"] for s in rows if s.get("ttft_first_token") is not None]  # noqa: E731
        cold, warm = ft([s for s in ok if s["cold"]]), ft([s for s in ok if not s["cold"]])
        out[name] = {
            "n": len(ok), "errors": len(mine) - len(ok), "requests": len(mine),
            "cold_median": statistics.median(cold) if cold else None, "warm_median": statistics.median(warm) if warm else None,
            "p50": pctl(ft(ok), 50), "p95": pctl(ft(ok), 95),
            "mean_output_tokens": statistics.mean(s["output_tokens"] for s in ok) if ok else None,
            "cache_read_total": sum(s["cache_read_input_tokens"] for s in ok),
            "cache_creation_total": sum(s["cache_creation_input_tokens"] for s in ok),
            "est_cost_per_call_usd": statistics.mean(cost_usd(s) for s in ok) if ok else None}
    return out


def table(summary: dict) -> str:
    f = lambda x: "-" if x is None else f"{x:.3f}"  # noqa: E731
    rows = ["variant                 n  err  cold   warm   p50    p95    outTok  cacheR  cacheW  $/call"]
    for n, m in summary.items():
        rows.append(f"{n:<22} {m['n']:>3} {m['errors']:>4}  {f(m['cold_median'])} {f(m['warm_median'])} {f(m['p50'])} {f(m['p95'])}"
                    f"  {f(m['mean_output_tokens'])[:6]:>6} {m['cache_read_total']:>7} {m['cache_creation_total']:>7}  "
                    f"{'-' if m['est_cost_per_call_usd'] is None else format(m['est_cost_per_call_usd'], '.6f')}")
    return "\n".join(rows)


def write_results(out_dir: Path, payload: dict, now: datetime | None = None) -> Path:
    """results/ttft/ttft-<UTC ts>.json, directory 700, file 600. The payload holds numbers and names only."""
    out_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = out_dir / f"ttft-{(now or datetime.now(timezone.utc)).strftime('%Y%m%dT%H%M%SZ')}.json"
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(payload, f, indent=1)
    return path


def plan_text(counts: dict[str, int], cap: int, seed: int) -> str:
    plan = make_plan(counts, seed)
    p = PRICES[voice_model()]
    est = len(plan) * (EST_IN * p.input + EST_OUT * p.output) / 1e6
    lines = [f"{n:<24} agent={VARIANTS[n].agent:<10} samples={c:<3} role settings={dict(VARIANTS[n].settings, retries=0)}"
             for n, c in counts.items()]
    return "\n".join([*lines, f"planned requests {len(plan)} of cap {cap} (spare for retries {cap - len(plan)}); seed {seed}",
                      f"estimated cost about {est:.4f} USD (~{EST_IN} in / {EST_OUT} out tokens per request, no cache discount)"])
