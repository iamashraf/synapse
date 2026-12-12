"""One call's story from the first ring or chat message to after the hang-up, joined by its call id, and the stages it is
missing. A chat that becomes a call keeps its call id (the voice-leg route), so the earlier chat is the same story.

Sources, each read only for this call id:
- call-state's audit file (AUDIT_LOG): checks, routing, tool calls with their policy rule, people's decisions, the end;
- call-state's event log (call_events): the ring (call.started), the escalation queue, offers and moves, the end;
- the stored call's transcript: one entry per line with its channel and, for an answer, the model, tokens, tool runs
  and memory reads (numbers and codes, never the words);
- the agent worker's audit rows (optional): tool outcomes, turn faults, the hang-up memory writes.

    python -m synapse.callstate.story CALL_ID [--worker-audit FILE|- ...] [--json]
    python -m synapse.callstate.story CALL_ID --dump-worker      (where the worker's trail is: the console)

Run where call-state's files are (the call-state container): it reads AUDIT_LOG and STATE_DB (or Postgres when
STORE_BACKEND=postgres) read-only. `-` reads the worker's rows from stdin, as --dump-worker prints them (the verified
chain under TOOLS_AUDIT_DIR and TOOLS_AUDIT_KEY_DIR, and the JSONL TOOLS_AUDIT_FILE). scripts/call_story.sh joins the
two containers. Exit 1 when a stage is missing, 2 when the call is not found.
"""
import argparse
import json
import os
import sqlite3
import sys
from pathlib import Path

from synapse.guard import mask_display

TOOLS = ("get_balance", "list_transactions", "list_cards", "open_dispute", "request_freeze", "confirm_freeze", "freeze_card",
         "request_order_card", "confirm_order_card", "order_card", "tool.connector_call",
         "tool.check", "tool.write", "tool.confirm")
CHECKS = ("verify", "voice_verify", "otp_verify", "dob_verify")


def _audit(e, *actions, outcome=None):
    return e["source"] == "callstate" and e["what"] in actions and (outcome is None or e["outcome"] in outcome)


def _answered(e):
    return e["source"] == "turn" and e["what"] == "line.agent"


# (stage, test on one entry): every story needs each of these
STAGES = (
    ("ring or first message", lambda e: e["source"] == "event" and e["what"] == "call.started"),
    ("caller line", lambda e: e["source"] == "turn" and e["what"] == "line.caller"),
    ("agent answer", _answered),
    ("model and tokens on an answer", lambda e: _answered(e) and "model" in e["detail"] and " in" in e["detail"]),
    ("identity check", lambda e: _audit(e, *CHECKS)),
    ("routing: hand-off decided", lambda e: _audit(e, "handoff")),
    ("routing: specialist joined", lambda e: _audit(e, "joined", outcome=("allowed",))),
    ("tool call with its policy rule", lambda e: _audit(e, *TOOLS) and "rule P" in e["detail"]),
    ("end", lambda e: e["source"] == "event" and e["what"] == "call.ended"),
    ("post-call memory write", lambda e: e["source"] == "worker" and e["what"] == "memory.save"),
)
CHAT_TO_VOICE = (
    ("chat line", lambda e: e["source"] == "turn" and e["channel"] == "chat"),
    ("chat moved to voice", lambda e: _audit(e, "voice_leg", outcome=("allowed",))),
    ("voice line after the move", lambda e: e["source"] == "turn" and e["channel"] == "voice"),
)


def _entry(at, source, what, outcome=None, detail="", channel=None, traced=True) -> dict:
    return {"at": at or "", "source": source, "what": what, "outcome": outcome, "detail": detail, "channel": channel, "traced": traced}


def from_audit(lines, call_id: str) -> list[dict]:
    """call-state's audit rows of the call: the action, outcome, reason code and policy rule; never ids or names."""
    out = []
    for line in lines:
        try:
            r = json.loads(line)
        except ValueError:
            continue
        if not isinstance(r, dict) or r.get("call_id") != call_id:
            continue
        detail = " ".join(x for x in (mask_display(str(r.get("reason") or "")), f"rule {r['rule']}" if r.get("rule") else "",
                                       f"agent {r['acting_agent']} prompt {r.get('prompt_version')}" if r.get("acting_agent") else "") if x)
        # staff rows (escalation.*, staff.*) are written outside a call snapshot and carry no trace id
        out.append(_entry(r.get("ts"), "callstate", str(r.get("action")), r.get("outcome"), detail, traced="trace_id" in r and r["trace_id"] is not None))
    return out


def from_events(rows) -> list[dict]:
    """(at, kind, trace_id, data) event rows of the call. Transcript events are left out: the stored transcript has the lines."""
    out = []
    for at, kind, trace_id, data in rows:
        if kind.startswith("call.transcript"):
            continue
        d = json.loads(data) if isinstance(data, str) else data or {}
        what = f"escalation.{d.get('state')}" if kind == "escalation" else kind
        out.append(_entry(at, "event", what, detail=f"reason {d['reason']}" if kind == "call.ended" and d.get("reason") else "",
                          traced=trace_id is not None))
    return out


def from_transcript(lines: list[dict]) -> list[dict]:
    """One entry per final line: who, channel and, on an answer, the turn's model, tokens, tool runs and memory reads."""
    out = []
    if lines and (cut := lines[0].get("cut")):  # the store keeps only the newest MAX_LINES (add_line counts the trimmed ones): say so, a story must not start mid-call unmarked
        out.append(_entry(lines[0].get("at"), "turn", "lines.cut", detail=f"{cut} earlier lines are no longer stored"))
    for l in lines or []:
        if l.get("final", True) is False:
            continue
        t, parts = l.get("timings") or {}, []
        if t.get("model"):
            parts.append(f"model {t['model']}")
        if t.get("input_tokens") is not None:
            parts.append(f"{t['input_tokens']} in, {t.get('output_tokens', '?')} out")
        parts += [f"tool {r['name']} {r['s']}s" + (f" x{r['attempts']}" if r.get("attempts") else "")
                  + (f" ({', '.join(f'{k}={v}' for k, v in r['args'].items())})" if r.get("args") else "")
                  + (f" {r['outcome']}" if r.get("outcome") else "") + (f" result {r['result'][:60]}" if r.get("result") else "")
                  for r in t.get("tools") or []]
        if t.get("memory_reads"):
            parts.append("memory " + ", ".join(f"{n} {k}" for k, n in t["memory_reads"].items()))
        out.append(_entry(l.get("at"), "turn", f"line.{l.get('who')}", detail=f"seq {l.get('seq')} " + "; ".join(parts),
                          channel=l.get("channel") or "voice"))
    return out


def from_worker(rows, call_id: str) -> list[dict]:
    return [_entry(r.get("ts"), "worker", str(r.get("action")), r.get("outcome"), mask_display(str(r.get("reason") or "")))
            for r in rows if isinstance(r, dict) and r.get("call_id") == call_id]


FIRST, LAST = ("call.started",), ("call.ended", "memory.save", "feedback")


def story(entries: list[dict]) -> list[dict]:
    """Oldest first, to the second: call-state's audit rows have no finer time. Within one second the ring goes first and the
    end and the post-call records last; the rest keep their source order."""
    return sorted(entries, key=lambda e: (e["at"][:19], 0 if e["what"] in FIRST else 2 if e["what"] in LAST else 1))


def gaps(entries: list[dict], trace_id: str | None, stages=STAGES) -> list[str]:
    """The stages with no record, and what is not joined to the call's trace."""
    missing = [name for name, test in stages if not any(test(e) for e in entries)]
    if cut := next((e for e in entries if e["what"] == "lines.cut"), None):
        missing.append("transcript: " + cut["detail"])
    if not trace_id:
        missing.append("trace id on the call (Langfuse off, or the creation span was not sampled)")
    elif untraced := sorted({e["what"] for e in entries if e["source"] in ("callstate", "event") and not e["traced"]}):
        missing.append("trace id on " + ", ".join(untraced))
    return missing


def worker_rows(call_id: str) -> list[dict]:
    """The worker's rows of the call from its verified chain and JSONL file, as the console reads them (tools_api)."""
    from synapse.console.tools_api import _chain_iter, tail_rows
    env = os.environ
    rows = list(tail_rows([Path(env.get("TOOLS_AUDIT_FILE", "/var/lib/synapse/tools-audit/tools-audit.jsonl"))]))
    if env.get("TOOLS_AUDIT_DIR") and env.get("TOOLS_AUDIT_KEY_DIR"):
        rows += [r for _, r in _chain_iter(Path(env["TOOLS_AUDIT_DIR"]), Path(env["TOOLS_AUDIT_KEY_DIR"]))]
    return [{k: r.get(k) for k in ("ts", "action", "outcome", "reason", "call_id")} for r in rows if r.get("call_id") == call_id]


def _connect():
    if os.environ.get("STORE_BACKEND", "sqlite") == "postgres":
        from synapse.callstate import pgconn
        conn = pgconn.connect()
        return conn, pgconn.translate
    path = os.environ.get("STATE_DB", "results/state.db")
    return sqlite3.connect(f"{Path(path).resolve().as_uri()}?mode=ro", uri=True), lambda sql: sql  # as_uri escapes ? and # in the path


def read(call_id: str, audit_path: str, worker_files=()) -> tuple[dict | None, list[dict]]:
    """(the call's channel, trace id and end, its entries) from the live stores, read-only."""
    conn, sql = _connect()
    try:
        row = conn.execute(sql("SELECT transcript, trace_id, channel, ended_reason FROM calls WHERE id=?"), (call_id,)).fetchone()
        if row is None:
            return None, []
        events = conn.execute(sql("SELECT at, kind, trace_id, data FROM call_events WHERE call_id=? ORDER BY seq"), (call_id,)).fetchall()
    finally:
        conn.close()
    lines = json.loads(row[0]) if isinstance(row[0], str) else row[0] or []
    with Path(audit_path).open() as f:
        entries = from_events(events) + from_audit(f, call_id) + from_transcript(lines)
    worker = []
    for p in worker_files:
        with (sys.stdin if str(p) == "-" else Path(p).open()) as f:
            worker += [r for r in (json.loads(x) for x in f if x.strip()) if isinstance(r, dict)]
    return {"trace_id": row[1], "channel": row[2], "ended": row[3]}, story(entries + from_worker(worker, call_id))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("call_id")
    ap.add_argument("--worker-audit", nargs="*", default=[], help="the agent worker's JSONL audit files (TOOLS_AUDIT_FILE)")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--dump-worker", action="store_true", help="print this call's worker rows as JSONL and stop")
    a = ap.parse_args(argv)
    if a.dump_worker:
        for r in worker_rows(a.call_id):
            print(json.dumps(r))
        return 0
    call, entries = read(a.call_id, os.environ.get("AUDIT_LOG", "results/audit.jsonl"), a.worker_audit)
    if call is None:
        print(f"call {a.call_id} not found", file=sys.stderr)
        return 2
    stages = STAGES + (CHAT_TO_VOICE if any(e["what"] == "voice_leg" for e in entries) else ())
    if not a.worker_audit:  # the worker's rows were not given: its stage is unknown, never reported missing
        stages = tuple(s for s in stages if s[0] != "post-call memory write")
    missing = gaps(entries, call["trace_id"], stages)
    if a.json:
        print(json.dumps({"call": {"id": a.call_id, **call}, "story": entries, "gaps": missing}, indent=1))
    else:
        print(f"call {a.call_id}  channel {call['channel']}  trace {call['trace_id'] or '-'}  ended {call['ended'] or '-'}")
        for e in entries:
            print(f"{e['at'][:23]:<23}  {e['source']:<9} {e['what']:<28} {e['outcome'] or '':<8} {e['detail']}")
        print("gaps: " + ("none" if not missing else "; ".join(missing)))
    return 1 if missing else 0


if __name__ == "__main__":
    sys.exit(main())
