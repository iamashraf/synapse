"""Voice load ramp: N real concurrent calls through LiveKit against the live stack, one step per run.

  DEMO_LLM_OK=1 .venv/bin/python -m scripts.perf.run step --n 10 --live [--ramp 30] [--procs K] [--call-usd X]
  .venv/bin/python -m scripts.perf.run analyze n10        # re-read Langfuse for a saved step, places no call
  .venv/bin/python -m scripts.perf.run compare n10 n20 n50
  .venv/bin/python -m scripts.perf.run compare --base b-a0 --base b-a0-again --arm b-a1 [--assume SPEECH_ENDPOINT_MAX=2.5]

Output: results/perf/<label>/{driver.json,step.json,report.md}. Guards, budget and stages: docs/4-testing.md (Voice load ramp)."""
import argparse
import fcntl
import json
import math
import multiprocessing as mp
import os
import queue
import subprocess
import sys
import time
import uuid
from pathlib import Path

from scripts.perf import core, sampler, traces, waterfall

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "results" / "perf"
APPROVED_CAP_USD = 20.0  # the owner's approved spend cap; must equal e2e/lib/live-run.mjs APPROVED_CAP_USD
DEFAULT_CALL_USD = 0.10  # per call until a step has measured one


def ledger_path():
    return Path(os.environ.get("SYNAPSE_SPEND_LEDGER") or traces.main_checkout() / ".superpowers/sdd/reports/demo-spend.md")


def per_call_usd(override):
    """The measured p90 cost per call of the latest step that has one, else the default; --call-usd wins."""
    if override is not None:
        return override, "--call-usd"
    done = sorted((p for p in OUT.glob("*/step.json")), key=lambda p: p.stat().st_mtime)
    for p in reversed(done):
        c = json.loads(p.read_text()).get("cost", {})
        if c.get("per_call_p90"):
            return c["per_call_p90"], f"measured in {p.parent.name}"
    return DEFAULT_CALL_USD, "default (no step measured yet)"


def reserve(path, label, n, per_call, cap):
    """Under one flock: read the ledger total, refuse a step whose projection passes what the cap leaves, else book it.
    Returns (token, projected)."""
    with open(path, "r+") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        spent = core.ledger_total(f.read())
        projected, left, ok = core.budget(spent, cap, n, per_call)
        print(f"budget: ledger ${spent:.2f} of cap ${cap:.2f}, ${left:.2f} left; step N={n} projected ${projected:.4f} (${per_call:.4f}/call x1.25)")
        if not ok:
            sys.exit(f"refused: projected ${projected:.4f} is more than the ${left:.2f} left")
        tok = uuid.uuid4().hex[:8]
        f.seek(0, 2)
        f.write(f"| {time.strftime('%Y-%m-%d')} | wav_caller[perf] step {label} N={n} | reserved {tok} | ~${projected:.6f} est. |\n")
        f.flush()
        os.fsync(f.fileno())
    return tok, projected


def settle(path, tok, projected, measured):
    """Annotate the step's line; the booked amount only goes up (to the measured cost), so the total errs high."""
    with open(path, "r+") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        lines = f.read().splitlines(keepends=True)
        for i, ln in enumerate(lines):
            if f"reserved {tok} |" in ln:
                amount = max(projected, measured or 0)
                lines[i] = ln.split(f"reserved {tok}")[0] + f"settled measured ${measured if measured is not None else float('nan'):.4f} | ~${amount:.6f} est. |\n"
        f.seek(0)
        f.write("".join(lines))
        f.truncate()


def drive(a, specs, wav_dir, guard):
    """Runs the shards, samples resources and applies the guard. Returns (calls, turns, generator, samples, aborted)."""
    ctx = mp.get_context("spawn")
    out, stop = ctx.Queue(), ctx.Event()
    procs = shards_for(a)
    t0 = time.time() + 3  # the shards' imports finish before the first call
    sm = sampler.Sampler(a.prefix)
    sm.start()
    shards = [ctx.Process(target=caller_main, args=(i, specs[i::procs], a.to_number, str(wav_dir), t0, out, stop), daemon=True) for i in range(procs)]
    for p in shards:
        p.start()
    calls, turns, gen, aborted, done = [], [], [], None, 0
    try:
        while done < procs:
            try:
                kind, x, y = out.get(timeout=0.5)
                if kind == "call":
                    calls.append(x)
                    turns += y
                    guard.finished(x["failure"] and x["failure"] != "aborted")
                    print(f"call {x['call']}: {x['failure'] or 'ok'} ({len(calls)}/{a.n})", flush=True)
                else:
                    gen.append(x)
                    done += 1
            except queue.Empty:
                if not any(p.is_alive() for p in shards) and out.empty():
                    aborted = aborted or "a shard process died"
                    break
            reason = guard.check(sm.latest and sm.latest.get("swap_gb"), guard.stop_file.exists())
            if reason and not aborted:
                aborted = reason
                print(f"ABORT: {reason}; hanging up our calls", flush=True)
                stop.set()
    except KeyboardInterrupt:
        aborted = "interrupted"
        stop.set()
    for p in shards:
        p.join(timeout=60)
    sm.stop()
    return calls, turns, gen, sm.samples, aborted


def shards_for(a):
    """--procs, else 10 calls a process: the 3-call smoke used ~4.4% of a core per call on one loop, so 10 stay near half a core."""
    return a.procs or max(1, math.ceil(a.n / 10))


def caller_main(*args):
    from scripts.perf import caller  # livekit loads in the shard only
    caller.shard_main(*args)


def analyze(d, outdir):
    """Langfuse read and join for a saved driver.json -> step.json + report.md."""
    calls, turns, warns = d["calls"], [], list(d.get("warnings", []))
    ids = {c["call_id"] for c in calls if c.get("call_id")}
    try:
        by_call, costs = traces.read(d["t_start"], ids, sum(1 for t in d["turns"] if t.get("t_first")))
    except Exception as e:  # noqa: BLE001  the calls are already paid for: keep the client numbers
        by_call, costs = {}, {}
        warns.append(f"Langfuse read failed ({type(e).__name__}): client-side numbers only")
    for c in calls:
        mine = [t for t in d["turns"] if t["call"] == c["call"]]
        if c.get("call_id") in by_call:
            j, w = traces.join(mine, traces.rows_from_obs(by_call[c["call_id"]]))
            warns += [f"call {c['call']}: {x}" for x in w]
        else:
            j = [dict(t, e2e_client=t["t_first"] - t["t_stop"]) for t in mine]
            if c.get("call_id"):
                warns.append(f"call {c['call']}: no Langfuse trace for session {c['call_id']}")
        for t in j:
            waterfall.annotate(t)
        turns += j
        if c.get("barge_missed"):
            warns.append(f"call {c['call']}: barge-in missed, {c['barge_missed']}")
    usd = [costs[i]["usd"] for i in ids if i in costs]
    missing = sum(costs[i]["missing"] for i in ids if i in costs)
    if missing:
        warns.append(f"{missing} model generation(s) had no cost in Langfuse: the measured cost errs low")
    p90 = core.pct(usd, 90) or 0.0
    cost = {"usd": round(sum(usd), 4), "per_call_mean": round(sum(usd) / len(usd), 4) if usd else 0.0, "per_call_p90": round(p90, 4),
            "projected": d["projected"], "calls_costed": len(usd),
            "tokens_per_call": {k: round(sum(costs[i][k] for i in ids if i in costs) / len(usd)) for k in ("input", "output", "cached")} if usd else {},
            "projection": {str(n): round(n * p90 * 1.25, 2) for n in (10, 20, 50, 100)}}
    for cls in ("tool", "knowledge", "handoff"):
        if not any(t.get("class") == cls for t in turns):
            warns.append(f"no turn classified {cls}: the scripted lines did not trigger it on this line/config")
    if skipped := sum(t.get("spans_skipped") or 0 for t in turns):
        warns.append(f"{skipped} stage span(s) skipped in the waterfall: an attribute was not readable")
    summ = core.summarize_step(calls, turns)
    res = {"label": d["label"], "n": d["n"], "meta": d["meta"], "aborted": d.get("aborted"), "classes": summ.pop("classes"), "summary": summ,
           "env": d.get("env", {}), "cost": cost, "generator": d["generator"], "warnings": warns,
           "resources": {"peaks": sampler.peaks(d["samples"], d["t_start"]), "samples": d["samples"]}, "calls": calls, "turns": turns}
    (outdir / "step.json").write_text(json.dumps(res, indent=1))
    report = core.step_report(res) + waterfall.section(res)
    (outdir / "report.md").write_text(report)
    print(report)
    return res


def step(a):
    if os.environ.get("DEMO_LLM_OK") != "1" or not a.live:
        sys.exit("refused: this places real LLM voice calls; pass --live with env DEMO_LLM_OK=1")
    if not 0 < a.cap <= APPROVED_CAP_USD:
        sys.exit(f"refused: --cap must be in (0, {APPROVED_CAP_USD}]")
    label = a.label or f"n{a.n}"
    outdir = OUT / label
    if (outdir / "driver.json").exists():
        sys.exit(f"refused: {outdir} already holds a step; pick another --label")
    think = tuple(float(x) for x in a.think.split(","))
    specs = core.plan(a.n, a.ramp, think, a.barge_every, a.seed)
    wav_dir = OUT / "wavs"
    from scripts.perf.caller import ensure_wavs
    ensure_wavs(wav_dir)
    swap = sampler.swap_gb(sampler._run(["sysctl", "vm.swapusage"]))
    if swap is not None and swap > a.max_swap_gb:
        sys.exit(f"refused: host swap is already {swap:.2f} GB, over the {a.max_swap_gb} GB abort line (free memory, or pass --max-swap-gb)")
    ledger = ledger_path()
    if not ledger.exists():
        sys.exit(f"refused: spend ledger {ledger} is missing")
    admission = core.admission_warnings(a.n, a.ramp)
    for w in admission:
        print(f"WARNING: {w}")
    usd, source = per_call_usd(a.call_usd)
    print(f"per-call estimate ${usd:.4f} ({source})")
    tok, projected = reserve(ledger, label, a.n, usd, a.cap)
    outdir.mkdir(parents=True, exist_ok=True)
    guard = core.Guard(a.max_swap_gb, stop_file=Path(a.stop_file))
    git = subprocess.run(["git", "-C", str(ROOT), "rev-parse", "--short", "HEAD"], capture_output=True, text=True).stdout.strip()
    d = {"label": label, "n": a.n, "t_start": time.time(), "env": core.arm_env(os.environ, a.arm), "projected": projected, "warnings": admission,
         "meta": {"git": git, "ramp_s": a.ramp, "think_s": list(think), "barge_every": a.barge_every, "seed": a.seed, "swap_start_gb": swap,
                  "max_swap_gb": a.max_swap_gb, "procs": shards_for(a), "per_call_usd": usd, "note": a.note}}
    measured = None
    try:
        d["calls"], d["turns"], d["generator"], d["samples"], d["aborted"] = drive(a, specs, wav_dir, guard)
        (outdir / "driver.json").write_text(json.dumps(d, indent=1))  # saved before Langfuse is read: the calls are paid for
        measured = analyze(d, outdir)["cost"]["usd"]
    finally:
        settle(ledger, tok, projected, measured)


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("step", help="place one step of N concurrent calls")
    s.add_argument("--n", type=int, required=True)
    s.add_argument("--label", help="default n<N>")
    s.add_argument("--live", action="store_true", help="required, with env DEMO_LLM_OK=1")
    s.add_argument("--ramp", type=float, default=30.0, help="s over which call starts are spread")
    s.add_argument("--think", default="1,3", help="min,max s of caller think time before each turn")
    s.add_argument("--barge-every", type=int, default=10, help="every k-th call (and the first) barges in on its first turn")
    s.add_argument("--seed", type=int, default=0)
    s.add_argument("--to-number", default="+15550100001", help="dialed number of the line under test")
    s.add_argument("--procs", type=int, help="shard processes (default ceil(N/10))")
    s.add_argument("--call-usd", type=float, help="per-call cost estimate (default: measured p90 of the latest step)")
    s.add_argument("--cap", type=float, default=APPROVED_CAP_USD, help="spend cap over the whole ledger, USD")
    s.add_argument("--max-swap-gb", type=float, default=6.0, help="abort when host swap used passes this")
    s.add_argument("--stop-file", default=str(OUT / "STOP"), help="abort when this file exists")
    s.add_argument("--prefix", default=os.environ.get("COMPOSE_PROJECT", "synapse"), help="container name prefix")
    s.add_argument("--note", default="")
    s.add_argument("--arm", action="append", default=[], metavar="KEY=VAL", help="stack env of this arm, recorded verbatim in step.json (repeatable)")
    an = sub.add_parser("analyze", help="re-read Langfuse for a saved step")
    an.add_argument("label")
    c = sub.add_parser("compare", help="compare steps")
    c.add_argument("labels", nargs="*")
    c.add_argument("--base", action="append", default=[], help="with --arm: base run(s), pooled; two give the A/A band")
    c.add_argument("--arm", help="with --base: the run to read against the pooled base")
    c.add_argument("--assume", action="append", default=[], metavar="KEY=VAL", help="env for old runs that recorded none")
    a = ap.parse_args()
    if a.cmd == "step":
        return step(a)
    if a.cmd == "analyze":
        return analyze(json.loads((OUT / a.label / "driver.json").read_text()), OUT / a.label)
    load = lambda l: json.loads((OUT / l / "step.json").read_text())
    if a.arm or a.base:
        if not (a.arm and a.base) or a.labels:
            sys.exit("compare: give --base LABEL (once or twice) with --arm LABEL, or only step labels")
        return print(core.compare_arms({l: load(l) for l in a.base}, {a.arm: load(a.arm)}, core.kv(a.assume)))
    if not a.labels:
        sys.exit("compare: give step labels, or --base and --arm")
    print(core.compare({l: load(l) for l in a.labels}))


if __name__ == "__main__":
    main()
