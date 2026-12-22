"""Langfuse (GET only) for the voice load ramp: per-turn stage timings and per-call cost, matched to our calls by call id
(the Langfuse session id), so other traffic on a shared Langfuse is ignored. Keys are read, never printed."""
import base64
import json
import os
import ssl
import subprocess
import time
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

TOL = 3.0  # s: a caller turn counts for a driver turn when its user_end is no earlier than t_stop - TOL


def main_checkout():
    """The main checkout (holds .env, .secrets, .pki and the spend ledger), also from a worktree; SYNAPSE_REPO overrides."""
    if os.environ.get("SYNAPSE_REPO"):
        return Path(os.environ["SYNAPSE_REPO"])
    common = subprocess.run(["git", "rev-parse", "--path-format=absolute", "--git-common-dir"], capture_output=True, text=True,
                            cwd=Path(__file__).parent, check=True).stdout.strip()
    return Path(common).parent


def _t(s):
    return datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp() if s else None


def _num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


NUM_ATTRS, BOOL_ATTRS, STR_ATTRS = ("first_token_s", "ttfb_s"), ("answer", "cancelled"), ("line",)  # span attributes after synapse.turn.
KNOWLEDGE_ATTRS = ("search_from",)  # after synapse.knowledge.: where the search began (workers.knowledge_search._search_stage)
STAGE_NAMES = ("eot_wait", "stt", "turn_hook", "llm", "tts", "playout", "knowledge", "knowledge_search")


def _bool(v):
    return True if v in (True, "true", "True") else False if v in (False, "false", "False") else None


def _text(v):
    return v if isinstance(v, str) else None


def _attrs(meta):
    """The attributes waterfall.py reads, typed; None when one is present but unreadable."""
    out = {}
    for prefix, names, conv in (("turn.", NUM_ATTRS, _num), ("turn.", BOOL_ATTRS, _bool), ("turn.", STR_ATTRS, _text), ("knowledge.", KNOWLEDGE_ATTRS, _text)):
        for k in names:
            if (key := "attributes.synapse." + prefix + k) in meta:
                if (v := conv(meta[key])) is None:
                    return None
                out[k] = v
    return out


def stage_spans(turn, obs):
    """(spans, skipped): the turn span's stage spans at any depth (a tool or the search may sit inside the hook), for
    scripts/perf/waterfall.py: name, start, end (epoch s) and the few attributes it reads. A span with an unreadable
    attribute is left out and counted."""
    kids = {}
    for x in obs:
        kids.setdefault(x.get("parentObservationId"), []).append(x)
    out, skipped, todo = [], 0, list(kids.get(turn["id"], []))
    while todo:
        x = todo.pop()
        todo += kids.get(x["id"], [])
        name, s, lat = x.get("name") or "", _t(x.get("startTime")), _num(x.get("latency"))
        if s is not None and lat is not None and (name in STAGE_NAMES or name.startswith("tool ")):
            a = _attrs(x.get("metadata") or {})
            if a is None:
                skipped += 1
            else:
                out.append({"n": name, "s": s, "e": s + lat, "a": a})
    return sorted(out, key=lambda x: x["s"]), skipped


def rows_from_turns(obs):
    """One row per `turn N: <class>` span (workers/turn_trace.py): its latency.* attributes, timed from the caller's stop
    (the span's start). Turn 0, before the first caller line, has no caller."""
    attr = lambda x, k: (x.get("metadata") or {}).get("attributes.synapse.turn." + k)
    rows = []
    for t in sorted((x for x in obs if attr(x, "class") is not None and x["name"].startswith("turn ")), key=lambda x: x["startTime"]):
        lat = lambda k: _num(attr(t, "latency." + k))
        ts, e2e, has_user = _t(t["startTime"]), lat("e2e_server"), attr(t, "class") != "opening"
        spans, skipped = stage_spans(t, obs)
        rows.append({"agent": (t.get("metadata") or {}).get("agent"), "t0": ts, "has_user": has_user, "ceiling_hit": attr(t, "eot.ceiling_hit"),
                     "first_speak": ts + e2e if has_user and e2e is not None else None, "e2e_server": e2e,
                     "user_end": ts if has_user else None, "class": attr(t, "class"), "spans": spans, "spans_skipped": skipped,
                     **{k: lat(k) for k in ("eot", "llm1", "llm2", "tool", "tts_ttfb", "handoff_span", "transfer_line_gap", "new_agent_gap")}})
    return rows


def rows_from_obs(obs):
    """One trace's observations -> one row per caller turn: from the turn spans, or for a call traced before them, one row
    per agent_turn. Times are seconds."""
    if rows := rows_from_turns(obs):
        return rows
    attr = lambda x, k: (x.get("metadata") or {}).get("attributes." + k)
    kids = {}
    for x in obs:
        kids.setdefault(x.get("parentObservationId"), []).append(x)

    def desc(x):
        for k in kids.get(x["id"], []):
            yield k
            yield from desc(k)

    handoffs = [x for x in obs if x["name"] == "handoff" and attr(x, "synapse.handoff.from") not in (None, "none")]
    rows = []
    turns_sorted = sorted((x for x in obs if x["name"] == "agent_turn"), key=lambda x: x["startTime"])
    user_turns = {t["id"] for t in turns_sorted if any(x["name"] == "turn_metrics" and attr(x, "synapse.turn.role") == "user" for x in desc(t))}
    for t in turns_sorted:
        d = list(desc(t))
        tm = {}
        for x in sorted((x for x in d if x["name"] == "turn_metrics"), key=lambda x: x["startTime"]):
            tm.setdefault(attr(x, "synapse.turn.role"), x)  # two assistant metrics in a turn: the first by start time
        u, a = tm.get("user"), tm.get("assistant")
        m = lambda x, k: _num(attr(x, "synapse.turn." + k)) if x else None
        ttft = [_num(attr(x, "gen_ai.response.time_to_first_chunk")) for x in sorted((x for x in d if x["name"] == "llm_request"), key=lambda x: x["startTime"])]
        spk = sorted((x for x in d if x["name"] == "agent_speaking"), key=lambda x: x["startTime"])
        tools = [x for x in d if x.get("type") == "TOOL"]
        ts = _t(t["startTime"])
        # the span starts at the agent_handoff item, after the old agent's own speech: first one after the turn start, before the next caller turn
        nxt = min((_t(y["startTime"]) for y in turns_sorted if y is not t and y["id"] in user_turns and _t(y["startTime"]) > ts), default=float("inf"))
        ho = sorted((x for x in handoffs if ts <= _t(x["startTime"]) < nxt), key=lambda x: x["startTime"])[:1] if u else []
        e2e = m(a, "e2e_latency") or _num(attr(t, "lk.e2e_latency"))
        first = _t(spk[0]["startTime"]) if spk else None
        names = " ".join(x["name"] for x in tools)
        knows = any(x["name"] == "knowledge_answer" for x in d)  # the knowledge search runs before the model, not as a tool
        rows.append({
            "agent": (t.get("metadata") or {}).get("agent"), "t0": ts, "has_user": bool(u), "first_speak": first, "e2e_server": e2e,
            "user_end": first - e2e if first is not None and e2e is not None else None,
            "eot": m(u, "end_of_turn_delay"), "llm1": ttft[0] if ttft else None, "llm2": ttft[1] if len(ttft) > 1 else None,
            "tool": sum(x.get("latency") or 0 for x in tools) if tools else None, "tts_ttfb": m(a, "tts_node_ttfb"),
            "handoff_span": ho[0].get("latency") if ho else None,
            "class": "handoff" if ho or "transfer" in names else "knowledge" if knows or "knowledge" in names else "tool" if tools else "no_tool"})
    for r in rows:  # hand-off turns: the caller's wait for the NEW agent's transfer line and for its answer
        if r["class"] != "handoff" or not r["has_user"]:
            continue
        nxt = min((x["t0"] for x in rows if x["has_user"] and x["t0"] > r["t0"]), default=float("inf"))
        new = [x for x in rows if r["t0"] < x["t0"] < nxt and x["agent"] != r["agent"]]
        line = next((x for x in new if x["first_speak"] is not None and x["llm1"] is None), None)  # code speaks it: no model request
        answer = next((x for x in new if x["first_speak"] is not None and x["llm1"] is not None), None)
        # with no old-agent speech the turn has no e2e; the new agent's first speech then carries the caller turn's e2e
        stop = r["user_end"] if r["user_end"] is not None else line["user_end"] if line else None
        r["transfer_line_gap"] = line["first_speak"] - stop if line and stop is not None else None
        r["new_agent_gap"] = answer["first_speak"] - stop if answer and stop is not None else None
    return rows


def join(driver_turns, rows):
    """Each answered driver turn takes the first unused caller turn whose user_end is >= t_stop - TOL. A barge-in turn keeps
    its class. Returns (turns, warnings)."""
    voice = sorted((r for r in rows if r["has_user"]), key=lambda r: r["t0"])
    used, out, warns = set(), [], []
    for d in driver_turns:
        r = dict(d, e2e_client=(d["t_first"] - d["t_stop"]) if d.get("t_first") is not None else None)
        if d.get("t_first") is not None:
            v = next((i for i, x in enumerate(voice) if i not in used and (x["user_end"] if x["user_end"] is not None else x["t0"]) >= d["t_stop"] - TOL), None)
            if v is None:
                warns.append(f"turn {d['turn']} ({d['line']}): no caller turn in the trace after it")
            else:
                used.add(v)
                x = voice[v]
                r.update({k: x.get(k) for k in ("agent", "ceiling_hit", "eot", "llm1", "llm2", "tool", "tts_ttfb", "handoff_span", "transfer_line_gap", "new_agent_gap", "e2e_server", "spans", "spans_skipped")})
                r["vad_end"] = x["t0"]  # the turn span starts at the caller's stop as the worker's VAD saw it
                r["class"] = d.get("class") or x["class"]
                r["playout"] = r["e2e_client"] - x["e2e_server"] if x.get("e2e_server") is not None else None
                if r["playout"] is not None and r["playout"] < 0:
                    warns.append(f"turn {d['turn']} ({d['line']}): playout {r['playout']:.2f} < 0: the caller heard audio (likely a filler) before the answer the server timed")
        out.append(r)
    return out, warns


def call_costs(generations):
    """{session id: {usd, input, output, cached, missing}} over the generations that used tokens (agent, observers,
    summaries); `missing` counts ones Langfuse gave no cost, so the total errs low and the report says so."""
    out = {}
    for g in generations:
        s = g.get("sessionId") or (g.get("metadata") or {}).get("attributes.langfuse.session.id")
        u = g.get("usageDetails") or {}
        if not s or not u.get("total"):
            continue  # speech generations (tts_*, user_turn) carry no tokens and no price
        c = out.setdefault(s, {"usd": 0.0, "input": 0, "output": 0, "cached": 0, "missing": 0})
        c["input"] += int(u.get("input", 0)) + int(u.get("input_cache_creation", 0))
        c["output"] += int(u.get("output", 0))
        c["cached"] += int(u.get("input_cached_tokens", 0))
        if g.get("totalCost") is None:
            c["missing"] += 1
        else:
            c["usd"] += g["totalCost"]
    return out


def client():
    """GET helper with keys from env or the main checkout's .env and .secrets/langfuse/secret_key."""
    root = main_checkout()
    env = {}
    if (p := root / ".env").exists():
        env = dict(l.split("=", 1) for l in p.read_text().splitlines() if "=" in l and not l.startswith("#"))
    pub = os.environ.get("LANGFUSE_PUBLIC_KEY") or env.get("LANGFUSE_PUBLIC_KEY", "")
    sp = root / ".secrets/langfuse/secret_key"
    sec = os.environ.get("LANGFUSE_SECRET_KEY") or (sp.read_text().strip() if sp.exists() else "")
    if not (pub.strip() and sec):
        raise SystemExit("Langfuse keys: set LANGFUSE_PUBLIC_KEY/LANGFUSE_SECRET_KEY or keep the repo .env and .secrets/langfuse/secret_key")
    auth = "Basic " + base64.b64encode(f"{pub.strip()}:{sec}".encode()).decode()
    host = os.environ.get("LANGFUSE_HOST", "https://127.0.0.1:3000").rstrip("/")
    ca = root / ".pki/ca/ca.crt"
    ctx = ssl.create_default_context(cafile=str(ca) if ca.exists() else None)
    ctx.check_hostname = False  # loopback by IP; the CA still verifies the chain

    def get(path, **q):
        url = f"{host}{path}?{urllib.parse.urlencode({k: v for k, v in q.items() if v is not None})}"
        with urllib.request.urlopen(urllib.request.Request(url, headers={"Authorization": auth}), timeout=60, context=ctx) as r:
            return json.load(r)
    return get


def paged(get, **q):
    cur = None
    while True:
        d = get("/api/public/v2/observations", limit=500, cursor=cur, **q)
        yield from d["data"]
        cur = (d.get("meta") or {}).get("cursor")
        if not cur or not d["data"]:
            return


def session(obs):
    return next((o.get("sessionId") or o["metadata"]["attributes.langfuse.session.id"] for o in obs
                 if o.get("sessionId") or (o.get("metadata") or {}).get("attributes.langfuse.session.id")), None)


def read(since_ts, call_ids, need_turns, tries=12):
    """(traces by call id, costs by call id) for our calls; waits up to tries*10 s for Langfuse ingestion to catch up."""
    get = client()
    since = datetime.fromtimestamp(since_ts - 120, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    for i in range(tries):
        by_call = {}
        # a turn's playout stage (turn spans), or turn_metrics on a call traced before them
        mine = {o["traceId"] for name in ("playout", "turn_metrics")
                for o in paged(get, name=name, fromStartTime=since, fields="core,basic") if o.get("sessionId") in call_ids}
        for t in mine:
            obs = list(paged(get, traceId=t, fields="core,basic,metadata"))
            by_call[session(obs)] = obs
        if sum(r["has_user"] for o in by_call.values() for r in rows_from_obs(o)) >= need_turns or i == tries - 1:
            break
        time.sleep(10)
    gens = list(paged(get, type="GENERATION", fromStartTime=since, fields="core,basic,usage,metadata"))
    return by_call, {k: v for k, v in call_costs(gens).items() if k in call_ids}
