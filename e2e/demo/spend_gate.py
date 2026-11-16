"""Fail-closed LLM spend gate shared by wav_caller.py and chat_case.py: validated cap/est, ledger reserved under flock BEFORE every call."""
import contextlib, fcntl, math, os, re, sys, time, uuid
from pathlib import Path

LEDGER = Path("/Users/USER/github_space/synapse/notes/sdd/reports/demo-spend.md")
APPROVED_CAP_USD = 8  # same approved cap as the integration-3 live-run guard (e2e/lib/live-run.mjs)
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
    return env_usd("DEMO_CALL_EST_USD", "0.01", env)


def cap_usd(env=os.environ):
    v = env_usd("DEMO_SPEND_CAP_USD", str(APPROVED_CAP_USD), env)
    if v > APPROVED_CAP_USD:
        sys.exit(f"refused: cap {v} is above the approved {APPROVED_CAP_USD} USD")
    return v


def ledger_total(text, path=LEDGER):
    """Running total = the last 'Total ... ~$X est. of' line plus every wav_caller/chat_case per-call line after it (legacy chat_case[CASE] lines included). Anything unparseable refuses."""
    base, extra, seen = 0.0, 0.0, False
    for ln in text.splitlines():
        m = re.search(r"~\$([0-9.]+) est\. of", ln)
        if ln.startswith("Total") and m:
            base, extra, seen = _usd(m.group(1), path), 0.0, True
        m = re.match(r"\| .* \| (?:wav_caller|chat_case)\[[^\]]*\] .*\| ~\$([0-9.]+) est\. \|", ln)
        if m:
            extra += _usd(m.group(1), path)
    if not seen:
        sys.exit(f"refused: spend file {path} is unreadable: no 'Total ... ~$X est. of' line")
    return base + extra


def _usd(s, path):
    try: v = float(s)
    except ValueError: v = float("nan")
    if not (math.isfinite(v) and v >= 0):
        sys.exit(f"refused: spend file {path} has an invalid total ({s}): refusing")
    return v


class Reserved(dict):
    """Handed out only by reservation(): proof that the spend was booked before the call."""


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
        path.write_text("Total after init: 0 harness calls, ~$0.00 est. of $8.\n")
    with open(path, "r+") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        gate(live, env, CALLS_MADE, max_calls, ledger_total(f.read(), path), est, cap)
        tok = uuid.uuid4().hex[:8]
        f.seek(0, 2); f.write(f"| {time.strftime('%Y-%m-%d')} | {tag}[gate] {line} | reserved {tok} | ~${est} est. |\n"); f.flush(); os.fsync(f.fileno())
        CALLS_MADE += 1
        fcntl.flock(f, fcntl.LOCK_UN)
    info = Reserved(settle="failed before result")
    try:
        yield info
    finally:  # annotate only; the estimate stays booked either way
        with open(path, "r+") as f:
            fcntl.flock(f, fcntl.LOCK_EX)
            t = f.read().replace(f"reserved {tok}", info["settle"], 1)
            f.seek(0); f.write(t); f.truncate()


