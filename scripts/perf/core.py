"""Pure parts of the voice load ramp: the call plan, percentiles, step summary, spend budget, abort guard, reports and compare.
No stack, no livekit: tests/test_perf_ramp.py covers it."""
import math
import random
import re

# name -> what the caller says. The class of a turn is read from its spans afterwards; these are what each line aims at on
# the main line (+15550100001, flow main_line): the front door has only verification tools, knowledge answers only after
# the hand-off to general_help.
LINES = {
    "content": "What can you help me with today?",
    "yesno": "Is this Synapse?",
    "verified": "Am I verified on this call?",
    "hours": "When does the airport branch open?",
    "age": "How old do I have to be to open a current account?",
    "lounge": "How many times a year can I use the airport lounge?",
}
HANDOFF_LINES = {"hours"}  # the new agent speaks ~7 s after the old one: a longer settle
SCRIPTS = [  # front door first (no-tool, tool), then the hand-off, then knowledge on the new agent
    ["content", "verified", "yesno", "hours", "age", "lounge"],
    ["yesno", "content", "verified", "hours", "lounge", "age"],
]
CLASSES = ["no_tool", "tool", "knowledge", "handoff", "barge_in"]  # the names tests/test_turn_perf.py uses, plus barge_in
STAGES = ["e2e_client", "eot", "llm1", "llm2", "tool", "tts_ttfb", "playout", "handoff_span", "transfer_line_gap", "new_agent_gap", "barge_stop", "answer_start", "residual"]
CALL_STAGES = ["connect", "agent_join", "greeting"]
FAILURES = ["no_token", "refused_by_limit", "join_failed", "no_agent", "no_greeting", "turn_hang", "dropped", "aborted"]


def plan(n, ramp_s, think=(1.0, 3.0), barge_every=10, seed=0):
    """n call specs: start offsets spread evenly over ramp_s, scripts alternated, every barge_every-th call (and the first,
    so a small step has one) barges in on its first turn, think time per turn drawn from a seeded RNG."""
    if n < 1 or ramp_s < 0 or not 0 <= think[0] <= think[1]:
        raise ValueError("need n >= 1, ramp >= 0 and 0 <= think min <= think max")
    rnd = random.Random(seed)
    return [{"call": i, "start": round(ramp_s * i / n, 3), "script": SCRIPTS[i % len(SCRIPTS)],
             "barge": i % barge_every == 0, "think": [round(rnd.uniform(*think), 2) for _ in SCRIPTS[i % len(SCRIPTS)]]}
            for i in range(n)]


def pct(xs, p):
    """Nearest-rank percentile of the numbers in xs; None when there are none."""
    xs = sorted(x for x in xs if isinstance(x, (int, float)))
    return xs[max(0, math.ceil(p / 100 * len(xs)) - 1)] if xs else None


def summary(values):
    """{p50_ms, p90_ms, p99_ms, max_ms, n} of seconds, as tests/test_turn_perf.py writes (plus p99); None when empty."""
    xs = [x for x in values if isinstance(x, (int, float))]
    if not xs:
        return None
    ms = lambda v: round(v * 1000, 1)
    return {"p50_ms": ms(pct(xs, 50)), "p90_ms": ms(pct(xs, 90)), "p99_ms": ms(pct(xs, 99)), "max_ms": ms(max(xs)), "n": len(xs)}


def concurrency(calls):
    """[(t, active)] step function from each call's (t_open, t_close), relative to the earliest open; peak alongside."""
    ev = sorted([(c["t_open"], 1) for c in calls if c.get("t_open")] + [(c["t_close"], -1) for c in calls if c.get("t_open") and c.get("t_close")])
    out, n = [], 0
    for t, d in ev:
        n += d
        out.append((round(t - ev[0][0], 2), n))
    return out, max((x[1] for x in out), default=0)


def summarize_step(calls, turns):
    """The step's numbers: per class and stage, per call stage, failures and achieved concurrency."""
    classes = {}
    for cls in CLASSES + ["all"]:
        rows = [t for t in turns if cls == "all" or t.get("class") == cls]
        st = {m: s for m in STAGES if (s := summary([r.get(m) for r in rows]))}
        if rows:
            classes[cls] = {"turns": len(rows), "stages": st}
    fails = {k: sum(c.get("failure") == k for c in calls) for k in FAILURES}
    series, peak = concurrency(calls)
    return {"classes": classes, "call_stages": {m: s for m in CALL_STAGES if (s := summary([c.get(m) for c in calls]))},
            "calls": len(calls), "calls_ok": sum(not c.get("failure") for c in calls), "failures": {k: v for k, v in fails.items() if v},
            "failure_rate": round(sum(fails.values()) / len(calls), 3) if calls else 0.0, "peak_concurrency": peak, "concurrency": series}


def admission_warnings(n, ramp_s, per_min=6, concurrent=12):
    """What the stack's one-address limits will refuse: the gateway admits per_min sessions a minute per IP (a constant in
    synapse/customer/session.py), call-state `concurrent` live calls (MAX_CONCURRENT_CALLS in compose)."""
    w = []
    admitted = min(n, per_min * (1 + int(ramp_s // 60)))
    if admitted < n:
        w.append(f"the gateway admits {per_min} sessions a minute per IP: about {n - admitted} of {n} calls will be refused_by_limit "
                 f"unless --ramp is at least {math.ceil((n - per_min) / per_min) * 60} s or the stack's limit is raised")
    if n > concurrent:
        w.append(f"call-state allows {concurrent} live calls by default (MAX_CONCURRENT_CALLS): N={n} passes it unless the stack raised it")
    return w


# ---------- spend ----------
LEDGER_LINE = re.compile(r"\| [^|]* \| (?:wav_caller|chat_case|d9)\[[^\]]*\] .*~\$(\S+) est\. \|\s*$")


def ledger_total(text):
    """Same total as the demo spend gate: the last 'Total ... ~$X est. of' line plus every per-call line after it, so the
    lines this suite writes (tag wav_caller[perf]) count for the other tools too. Unreadable raises ValueError."""
    base, extra, seen = 0.0, 0.0, False
    for ln in text.splitlines():
        m = re.search(r"~\$(\S+) est\. of", ln)
        if ln.startswith("Total") and m:
            base, extra, seen = _usd(m.group(1)), 0.0, True
        elif re.match(r"\| .*?\| (?:wav_caller|chat_case|d9)\[", ln):
            if m := LEDGER_LINE.match(ln):
                extra += _usd(m.group(1))
            elif not re.match(r"\| [^|]* \| (?:wav_caller|chat_case)\[[^\]]*\] correction \|[^~]*~\$-[0-9.]+ \|\s*$", ln):
                raise ValueError(f"malformed spend line: {ln[:80]}")
    if not seen:
        raise ValueError("no 'Total ... ~$X est. of' line")
    return base + extra


def _usd(s):
    v = float(s) if re.fullmatch(r"[0-9.]+(e-?[0-9]+)?", s) else float("nan")
    if not (math.isfinite(v) and v >= 0):
        raise ValueError(f"invalid amount {s}")
    return v


def budget(spent, cap, n, per_call_usd, margin=1.25):
    """(projected, left, ok): the step's projected cost (n calls at per_call_usd, with margin) against what the cap leaves."""
    if not all(math.isfinite(x) and x >= 0 for x in (spent, cap, per_call_usd)) or n < 1:
        raise ValueError("budget needs finite non-negative amounts and n >= 1")
    projected, left = round(n * per_call_usd * margin, 4), round(cap - spent, 4)
    return projected, left, projected <= left


class Guard:
    """Abort rules checked while a step runs: host swap, failure rate over the last `window` finished calls (only once
    `min_calls` have finished, so one early failure of a small step does not stop it), and a stop file."""

    def __init__(self, max_swap_gb=6.0, window=20, max_rate=0.3, min_calls=10, stop_file=None):
        self.max_swap_gb, self.window, self.max_rate, self.min_calls, self.stop_file = max_swap_gb, window, max_rate, min_calls, stop_file
        self.outcomes = []

    def finished(self, failed):
        self.outcomes.append(bool(failed))

    def check(self, swap_gb=None, stop_exists=False):
        """The reason to abort now, or None."""
        if stop_exists:
            return f"stop file {self.stop_file} exists"
        if swap_gb is not None and swap_gb > self.max_swap_gb:
            return f"host swap {swap_gb:.2f} GB > {self.max_swap_gb} GB"
        last = self.outcomes[-self.window:]
        if len(self.outcomes) >= self.min_calls and sum(last) / len(last) > self.max_rate:
            return f"failure rate {sum(last)}/{len(last)} of the last finished calls > {self.max_rate:.0%}"
        return None


# ---------- reports ----------
def _ms(s, k):
    return "-" if not s else f"{s[k] / 1000:.2f}"


def step_report(res):
    """Markdown for one step's JSON."""
    s = res["summary"]
    L = [f"# Voice load step N={res['n']} ({res['label']})", "",
         f"Calls {s['calls']}, ok {s['calls_ok']}, failure rate {s['failure_rate']:.0%}, peak concurrency {s['peak_concurrency']}."
         + (f" **Aborted: {res['aborted']}**" if res.get("aborted") else ""),
         f"Failures: {s['failures'] or 'none'}. Cost: ${res['cost']['usd']:.4f} measured (${res['cost']['per_call_p90']:.4f} p90 per call), "
         f"projected ${res['cost']['projected']:.4f}. Tokens per call: {res['cost'].get('tokens_per_call') or '-'}.",
         f"Projected cost per step at this p90 (x1.25): {res['cost'].get('projection') or '-'}.", "",
         f"Arm env: {res.get('env') or 'not recorded'}.",
         "Seconds. e2e_client = caller's last sample -> first loud agent audio. playout = e2e_client - server e2e_latency. "
         "barge_stop = caller starts talking over the agent -> agent audio stops.", "",
         "## Per class and stage (p50 / p90 / p99 / max, n)", "| class | turns | stage | p50 | p90 | p99 | max | n |", "|---|---|---|---|---|---|---|---|"]
    for cls, c in res["classes"].items():
        for m, x in c["stages"].items():
            L.append(f"| {cls} | {c['turns']} | {m} | {_ms(x, 'p50_ms')} | {_ms(x, 'p90_ms')} | {_ms(x, 'p99_ms')} | {_ms(x, 'max_ms')} | {x['n']} |")
    fast, hld = split(res)
    if fast or hld:
        L += ["", f"## Held (eot >= {HELD_FRAC} x ceiling, ceiling {(res.get('env') or {}).get('SPEECH_ENDPOINT_MAX') or DEFAULT_CEILING}) and fast turns, p50 / p90 (n)",
              "| class | held share | stage | fast | held |", "|---|---|---|---|---|"]
        for cls in CLASSES + ["all"]:
            f, h = [t for t in fast if cls == "all" or t.get("class") == cls], [t for t in hld if cls == "all" or t.get("class") == cls]
            if not (f or h):
                continue
            for m in STAGES:
                sf, sh = summary([t.get(m) for t in f]), summary([t.get(m) for t in h])
                if sf or sh:
                    cell = lambda x: "-" if not x else f"{_ms(x, 'p50_ms')} / {_ms(x, 'p90_ms')} ({x['n']})"
                    L.append(f"| {cls} | {len(h)}/{len(f) + len(h)} = {len(h) / (len(f) + len(h)):.0%} | {m} | {cell(sf)} | {cell(sh)} |")
    L += ["", "## Per call", "| stage | p50 | p90 | p99 | max | n |", "|---|---|---|---|---|---|"]
    L += [f"| {m} | {_ms(x, 'p50_ms')} | {_ms(x, 'p90_ms')} | {_ms(x, 'p99_ms')} | {_ms(x, 'max_ms')} | {x['n']} |" for m, x in s["call_stages"].items()]
    L += ["", "## Resources (peak over the step)", "| series | peak | at s |", "|---|---|---|"]
    L += [f"| {k} | {v['peak']} | {v['at']} |" for k, v in res.get("resources", {}).get("peaks", {}).items()]
    L += ["", "## Load generator", "| shard | calls | loop lag p99 ms | loop lag max ms | cpu % | max RSS MB |", "|---|---|---|---|---|---|"]
    L += [f"| {g['shard']} | {g['calls']} | {g['lag_p99_ms']} | {g['lag_max_ms']} | {g['cpu_pct']} | {g.get('rss_mb', '-')} |" for g in res.get("generator", [])]
    return "\n".join(L + [""] + [f"WARNING: {w}" for w in res.get("warnings", [])]) + "\n"


# ---------- arms: env, held/fast split, bootstrap compare ----------
PERF_ENV = ("FLOW_ENGINE", "MAX_CONCURRENT_CALLS", "COMPOSE_PROJECT", "PERF_PROVIDER_DELAY_S")  # beside every SPEECH_*
HELD_FRAC, DEFAULT_CEILING = 0.9, 2.5
BOOT_N, BOOT_SEED = 2000, 0


def kv(items):
    """['K=V', ...] -> {K: V}; a bad item raises ValueError."""
    out = {}
    for i in items or []:
        k, sep, v = i.partition("=")
        if not (k and sep):
            raise ValueError(f"expected KEY=VAL, got {i!r}")
        out[k] = v
    return out


def arm_env(environ, arm=()):
    """The arm's env as the run sees it: every SPEECH_* and PERF_ENV of the run's own process, then --arm KEY=VAL verbatim on top.
    The stack's own env is not read: pass what differs there with --arm."""
    return {**{k: v for k, v in environ.items() if k.startswith("SPEECH_") or k in PERF_ENV}, **kv(arm)}


def held(turn, env):
    """True when the endpoint ceiling decided the turn: its own eot.ceiling_hit when recorded, else eot >= 0.9 x the ceiling
    (arm env SPEECH_ENDPOINT_MAX, default 2.5). None when neither is known."""
    if turn.get("ceiling_hit") is not None:
        return turn["ceiling_hit"] in (True, "true", "True")
    if turn.get("eot") is None:
        return None
    return turn["eot"] >= HELD_FRAC * float(env.get("SPEECH_ENDPOINT_MAX") or DEFAULT_CEILING)


def split(res, assume=None):
    """(fast, held) turn lists of a step JSON; `assume` fills env keys an old step did not record."""
    env = {**(assume or {}), **(res.get("env") or {})}
    flags = [(t, held(t, env)) for t in res.get("turns", [])]
    return [t for t, h in flags if h is False], [t for t, h in flags if h]


def _median(xs):
    xs = sorted(xs)
    return (xs[(len(xs) - 1) // 2] + xs[len(xs) // 2]) / 2


def boot_diff(a, b):
    """(b p50 - a p50, lo, hi): bootstrap 95% band over 2000 resamples of both samples, fixed seed."""
    rnd = random.Random(BOOT_SEED)
    d = sorted(_median(rnd.choices(b, k=len(b))) - _median(rnd.choices(a, k=len(a))) for _ in range(BOOT_N))
    return _median(b) - _median(a), d[int(0.025 * BOOT_N)], d[int(0.975 * BOOT_N) - 1]


def compare_arms(bases, arm, assume=None):
    """bases, arm: {label: step JSON}. Per stage, arm minus pooled base p50 on FAST turns with a bootstrap band. With two bases
    their own difference (with its band) is the A/A check: an arm result is 'within A/A noise' when its band includes 0 or it is smaller than the A/A difference."""
    vals = lambda res, m: [t[m] for t in split(res, assume)[0] if t.get(m) is not None]
    pooled = lambda m: [v for r in bases.values() for v in vals(r, m)]
    (la, ra), = arm.items()
    two = list(bases.values())[:2] if len(bases) > 1 else None
    out = [f"arm {la} vs pooled base {'+'.join(bases)}; seconds, p50 of fast turns (held excluded), bootstrap 95% band, {BOOT_N} resamples seed {BOOT_SEED}",
           "A/A: " + (f"{list(bases)[1]} minus {list(bases)[0]}" if two else "none (one base: only the arm's own band is checked)"), "",
           "| stage | n base | n arm | arm - base | band | A/A band | verdict |", "|---|---|---|---|---|---|---|"]
    for m in STAGES:
        b, x = pooled(m), vals(ra, m)
        if len(b) < 2 or len(x) < 2:
            continue
        d, lo, hi = boot_diff(b, x)
        aa = boot_diff(vals(two[0], m), vals(two[1], m))[1:] if two and all(len(vals(r, m)) > 1 for r in two) else None
        noisy = lo <= 0 <= hi or (aa is not None and abs(d) < abs(_median(vals(two[1], m)) - _median(vals(two[0], m))))
        verdict = ("within A/A noise" if aa else "within noise (no A/A)") if noisy else "outside band"
        out.append(f"| {m} | {len(b)} | {len(x)} | {d:+.2f} | {lo:+.2f} to {hi:+.2f} | " + (f"{aa[0]:+.2f} to {aa[1]:+.2f}" if aa else "-") + f" | {verdict} |")
    return "\n".join(out) + "\n"


def delta(a, b):
    """'+0.12 (+8%)' of b against a; '-' when either is missing."""
    if a is None or b is None:
        return "-"
    return f"{b - a:+.2f} ({(b - a) / a * 100:+.0f}%)" if a else f"{b - a:+.2f}"


def compare(steps):
    """steps: {label: step JSON}. p50 / p90 per class and stage for each step, deltas against the first, then failures,
    concurrency and resource peaks."""
    labels = list(steps)
    S = {l: steps[l]["summary"] for l in labels}
    sec = lambda x, k: None if not x else x[k] / 1000
    out = ["| class | stage | " + " | ".join(labels) + "".join(f" | {l} d-p50 | {l} d-p90" for l in labels[1:]) + " |",
           "|" + "---|" * (2 + len(labels) + 2 * (len(labels) - 1))]
    for cls in CLASSES + ["all"]:
        for m in STAGES:
            cells = [steps[l]["classes"].get(cls, {}).get("stages", {}).get(m) for l in labels]
            if not any(cells):
                continue
            row = [f"{_ms(c, 'p50_ms')} / {_ms(c, 'p90_ms')} (n={c['n'] if c else 0})" for c in cells]
            for c in cells[1:]:
                row += [delta(sec(cells[0], "p50_ms"), sec(c, "p50_ms")), delta(sec(cells[0], "p90_ms"), sec(c, "p90_ms"))]
            out.append(f"| {cls} | {m} | " + " | ".join(row) + " |")
    out += ["", "| step | calls | ok | failure rate | failures | peak concurrency | aborted |", "|---|---|---|---|---|---|---|"]
    out += [f"| {l} | {S[l]['calls']} | {S[l]['calls_ok']} | {S[l]['failure_rate']:.0%} | {S[l]['failures'] or '-'} | {S[l]['peak_concurrency']} | {steps[l].get('aborted') or '-'} |" for l in labels]
    keys = sorted({k for l in labels for k in steps[l].get("resources", {}).get("peaks", {})})
    if keys:
        out += ["", "| resource peak | " + " | ".join(labels) + " |", "|" + "---|" * (1 + len(labels))]
        out += [f"| {k} | " + " | ".join(str(steps[l].get("resources", {}).get("peaks", {}).get(k, {}).get("peak", "-")) for l in labels) + " |" for k in keys]
    for l in labels[1:]:  # only N should differ between steps
        a, b = steps[labels[0]].get("meta") or {}, steps[l].get("meta") or {}
        out += [f"WARNING: {labels[0]} vs {l}: meta '{k}' differs ({a.get(k)} vs {b.get(k)})" for k in ("git", "ramp_s", "think_s", "barge_every", "seed") if a.get(k) != b.get(k)]
    return "\n".join(out) + "\n"
