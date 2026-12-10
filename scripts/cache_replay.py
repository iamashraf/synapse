"""Prompt-cache hit ratio per call site, from recorded usage or from a simulated cache. No API calls, no prompt text.

  python scripts/cache_replay.py --usage calls.jsonl     # one JSON per call: site, model, input_tokens,
                                                         #   cache_creation_input_tokens, cache_read_input_tokens
  python scripts/cache_replay.py --from-ledger usage.jsonl  # usage_summary lines (USAGE_SUMMARY_FILE), per role
  python scripts/cache_replay.py --simulate [--gap 180]  # current request shapes against a simulated cache

hit ratio = cache_read / (input + cache_creation + cache_read). The simulation is a model of
https://platform.claude.com/docs/en/build-with-claude/prompt-caching : a breakpoint caches the prefix up to it
if the prefix has at least the model's minimum tokens; an entry lives 5 minutes from its last use.
"""
import argparse
import json
import sys
from collections import defaultdict

MIN_TOKENS = {"claude-haiku-5-5": 512, "claude-sonnet-5-5": 512}
TTL_S = 300


def ratio(c: dict) -> float:
    t = c["input"] + c["creation"] + c["read"]
    return c["read"] / t if t else 0.0


def aggregate(rows) -> dict:
    out: dict = defaultdict(lambda: {"calls": 0, "input": 0, "creation": 0, "read": 0})
    for r in rows:
        for key in (r["site"], "ALL"):
            a = out[key]
            a["calls"] += r.get("calls", 1)
            a["input"] += r["input_tokens"]
            a["creation"] += r.get("cache_creation_input_tokens", 0)
            a["read"] += r.get("cache_read_input_tokens", 0)
    return dict(out)


def read_usage(path: str):
    with open(path, encoding="utf-8") as f:
        for line in f:
            try:
                d = json.loads(line)
                d["site"], d["input_tokens"]  # required keys
                yield d
            except (ValueError, KeyError, TypeError):
                continue  # torn or foreign line


def read_ledger(path: str):
    """usage_summary lines: one row per role per summary (aggregated counts, not per call)."""
    with open(path, encoding="utf-8") as f:
        for line in f:
            try:
                d = json.loads(line)
                if d["event"] != "usage_summary":
                    continue
                for role, u in d["agents"].items():
                    yield {"site": role, "calls": u["requests"], "input_tokens": u["input"],
                           "cache_creation_input_tokens": u["cache_creation"], "cache_read_input_tokens": u["cache_read"]}
            except (ValueError, KeyError, TypeError, AttributeError):
                continue


class SimCache:
    def __init__(self):
        self.live: dict = {}  # (model, prefix_id) -> expiry

    def send(self, t: float, req: dict) -> dict:
        """req: site, model, prefix_id, prefix_tokens (up to the last breakpoint; 0 = no breakpoint), tail_tokens."""
        p, key = req["prefix_tokens"], (req["model"], req["prefix_id"])
        use = {"site": req["site"], "model": req["model"], "t": t, "input_tokens": req["tail_tokens"],
               "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0}
        if p and p >= MIN_TOKENS.get(req["model"], 1024):
            if self.live.get(key, -1) >= t:
                use["cache_read_input_tokens"] = p
            else:
                use["cache_creation_input_tokens"] = p
            self.live[key] = t + TTL_S  # a hit refreshes the entry
        else:
            use["input_tokens"] += p
        return use


# Token sizes are estimates (chars / 3.5 over the real prompt and tool files).
# Shapes: voice marks system-before-caller-section + last tool only (never a message);
# observers mark system + the one tool; the summariser's system is under the model's minimum, so nothing is cached.
H = "claude-haiku-5-5"
VOICE_PREFIX = {"front_door": 860, "lost_card": 1080, "products_loans": 578}
OBSERVER_PREFIX = {"sentiment": 390, "guardrail": 450, "quality": 400}


def scenario(calls=10, turns=6, call_gap=180.0, turn_gap=12.0, agent="front_door"):
    """Dense demo traffic: `calls` calls, `turns` caller turns each; every turn = one voice request (two when it
    calls a tool, every third turn) + three observer requests. History grows 150 tokens a turn (appended, uncached)."""
    reqs = []
    for c in range(calls):
        t0 = c * call_gap
        for k in range(turns):
            t = t0 + k * turn_gap
            hist = 150 * k + 60
            for j in range(2 if k % 3 == 2 else 1):
                reqs.append((t + j, {"site": "voice", "model": H, "prefix_id": "voice:" + agent,
                                     "prefix_tokens": VOICE_PREFIX[agent], "tail_tokens": hist + 120 * j}))
            for o, n in OBSERVER_PREFIX.items():
                reqs.append((t + 3, {"site": "observer", "model": H, "prefix_id": "obs:" + o,
                                     "prefix_tokens": n, "tail_tokens": 150}))
        reqs.append((t0 + turns * turn_gap, {"site": "summariser", "model": H, "prefix_id": "sum", "prefix_tokens": 0,
                                             "tail_tokens": 900}))
    return sorted(reqs, key=lambda x: x[0])


def simulate(**kw):
    cache = SimCache()
    return [cache.send(t, r) for t, r in scenario(**kw)]


def report(rows, source: str) -> str:
    agg = aggregate(rows)
    lines = [f"source: {source}", f"{'site':<12}{'calls':>7}{'input':>9}{'cache_creation':>16}{'cache_read':>12}{'hit ratio':>11}"]
    for k in sorted(agg, key=lambda k: (k == "ALL", k)):
        a = agg[k]
        lines.append(f"{k:<12}{a['calls']:>7}{a['input']:>9}{a['creation']:>16}{a['read']:>12}{ratio(a):>11.4f}")
    return "\n".join(lines)


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--usage")
    g.add_argument("--from-ledger")
    g.add_argument("--simulate", action="store_true")
    p.add_argument("--gap", type=float, default=180.0, help="seconds between calls (simulation)")
    p.add_argument("--per-call", action="store_true", help="also print every request's usage")
    a = p.parse_args(argv)
    if a.simulate:
        rows, src = simulate(call_gap=a.gap), f"SIMULATED (call gap {a.gap:.0f}s, haiku-5-5 min 512, TTL 5m)"
    elif a.usage:
        rows, src = list(read_usage(a.usage)), f"real/recorded: {a.usage}"
    else:
        rows, src = list(read_ledger(a.from_ledger)), f"real ledger: {a.from_ledger}"
    if a.per_call:
        for r in rows:
            print(r)
    print(report(rows, src))
    return 0


if __name__ == "__main__":
    sys.exit(main())
