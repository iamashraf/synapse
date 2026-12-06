"""Fail-closed LLM spend gate shared by wav_caller.py and chat_case.py: validated cap/est, ledger reserved under flock BEFORE every call."""
import contextlib, fcntl, math, os, re, sys, time, uuid
from pathlib import Path

LEDGER = Path(__file__).resolve().parents[2] / "notes/sdd/reports/demo-spend.md"
APPROVED_CAP_USD = 20  # same approved cap as the integration-3 live-run guard (e2e/lib/live-run.mjs)
DEFAULT_CAP_USD = 6  # owner's cap for the scripted-caller ledger (raised from 4 on 2026-12-05)
CALLS_MADE = 0  # calls reserved by this process; gate refuses once it reaches --max-calls


def env_usd(name, default, env=os.environ):
    """Positive finite USD from env, else refuse (mirrors resolveCap in e2e/lib/live-run.mjs)."""
    raw = env.get(name, default)
    try: v = float(raw)
    except (TypeError, ValueError): v = float("nan")
    if not (math.isfinite(v) and v > 0):
        sys.exit(f"refused: {name}={raw!r} must be a positive number of USD")
    return v


# DEMO_CALL_EST_USD 0.01 deliberately over-estimates the real ~$0.001/call (Langfuse): the cap is a ceiling on estimates, not a measured bill.
def call_est(env=os.environ):
    v = env_usd("DEMO_CALL_EST_USD", "0.01", env)
    if v < 1e-6:  # the ledger writes 6 decimals: anything smaller would book as 0
        sys.exit(f"refused: DEMO_CALL_EST_USD={v!r} is below 0.000001")
    return v


def cap_usd(env=os.environ):
    v = env_usd("DEMO_SPEND_CAP_USD", str(DEFAULT_CAP_USD), env)
    if v > APPROVED_CAP_USD:
        sys.exit(f"refused: cap {v} is above the approved {APPROVED_CAP_USD} USD")
    return v


def ledger_total(text, path=LEDGER):
    """Running total = the last 'Total ... ~$X est. of' line plus every wav_caller/chat_case per-call line after it (legacy chat_case[CASE] lines included). Anything unparseable refuses."""
    base, extra, seen = 0.0, 0.0, False
    for ln in text.splitlines():
        m = re.search(r"~\$(\S+) est\. of", ln)
        if ln.startswith("Total") and m:
            base, extra, seen = _usd(m.group(1), path), 0.0, True
        elif re.match(r"\| .*?\| (?:wav_caller|chat_case|d9)\[", ln):  # a per-call line: must parse or the run refuses
            m = re.match(r"\| [^|]* \| (?:wav_caller|chat_case|d9)\[[^\]]*\] .*~\$(\S+) est\. \|\s*$", ln)
            if m: extra += _usd(m.group(1), path)
            elif re.match(r"\| [^|]* \| (?:wav_caller|chat_case)\[[^\]]*\] correction \|[^~]*~\$-[0-9.]+ \|\s*$", ln): pass  # legacy negative correction: ignored, so the total only errs high
            else: sys.exit(f"refused: spend file {path} has a malformed per-call line: refusing")
    if not seen:
        sys.exit(f"refused: spend file {path} is unreadable: no 'Total ... ~$X est. of' line")
    return base + extra


def _usd(s, path):
    try: v = float(s)
    except ValueError: v = float("nan")
    if not (math.isfinite(v) and v >= 0):
        sys.exit(f"refused: spend file {path} has an invalid total ({s}): refusing")
    return v


_TOKEN = object()  # module-private: only reservation() holds it


class Reserved(dict):
    """Handed out only by reservation(): proof that the spend was booked before the call. A hand-built one raises."""
    def __init__(self, token=None, **kw):
        if token is not _TOKEN: raise TypeError("Reserved can only be minted by spend_gate.reservation()")
        super().__init__(**kw)


def gate(live, env, calls, max_calls, total, est, cap):
    """Exit unless this call is allowed."""
    if env.get("DEMO_LLM_OK") != "1" or not live:
        sys.exit("refused: real LLM call needs env DEMO_LLM_OK=1 AND --live")
    if not 1 <= max_calls <= 5:
        sys.exit("refused: --max-calls must be 1..5")
    if calls >= max_calls:
        sys.exit(f"refused: {max_calls} call(s) per invocation reached")
    if total + est > cap:
        sys.exit(f"refused: ledger ${total:.2f} + ${est:.2f} would pass cap ${cap:.2f}")


@contextlib.contextmanager
def reservation(line, live, env=os.environ, max_calls=1, path=None, init=False, tag="wav_caller"):
    """Under one exclusive flock: check, then book the estimate BEFORE the call; settle the line after (a crash leaves it booked)."""
    global CALLS_MADE
    path = path or LEDGER
    est, cap = call_est(env), cap_usd(env)
    if not path.exists():
        if not init:
            sys.exit(f"refused: spend file {path} is missing: refusing (pass --init-ledger only for the very first run, with the owner's say)")
        path.write_text("Total after init: 0 harness calls, ~$0.00 est. of $2.\n")
    with open(path, "r+") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        gate(live, env, CALLS_MADE, max_calls, ledger_total(f.read(), path), est, cap)
        tok = uuid.uuid4().hex[:8]
        est = float(f"{est:.6f}")  # what is written is what is checked: fixed-point only, never 1e-05
        f.seek(0, 2); f.write(f"| {time.strftime('%Y-%m-%d')} | {tag}[gate] {line} | reserved {tok} | ~${est:.6f} est. |\n"); f.flush(); os.fsync(f.fileno())
        CALLS_MADE += 1
        fcntl.flock(f, fcntl.LOCK_UN)
    info = Reserved(_TOKEN, settle="failed before result")
    try:
        yield info
    finally:  # annotate only; the estimate stays booked either way
        with open(path, "r+") as f:
            fcntl.flock(f, fcntl.LOCK_EX)
            t = f.read().replace(f"reserved {tok}", info["settle"], 1)
            f.seek(0); f.write(t); f.truncate()




if __name__ == "__main__":  # `spend_gate.py reserve --label d9 --live [--est USD]`: book one call for a non-python caller; exit 0 = booked, non-zero = refused
    import argparse
    a = argparse.ArgumentParser(); a.add_argument("cmd", choices=["reserve"]); a.add_argument("--label", required=True)
    a.add_argument("--est"); a.add_argument("--live", action="store_true"); a.add_argument("--ledger"); a.add_argument("--init-ledger", action="store_true")
    a = a.parse_args(); env = dict(os.environ)
    if a.est is not None: env["DEMO_CALL_EST_USD"] = a.est
    with reservation(a.label, a.live, env, 1, Path(a.ledger) if a.ledger else None, a.init_ledger, tag="d9") as info:
        info["settle"] = "booked by CLI, caller posts next"
