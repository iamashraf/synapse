"""Per-turn waterfall of the voice load ramp: where each second between the caller's last sample and the first answer audio went.

Pure, no stack: tests/test_perf_waterfall.py covers it. `annotate` reads one joined turn (its Langfuse stage spans from
traces.rows_from_turns plus the caller's own clock) and `section` renders the report block.

Two clocks. The worker (in the podman VM) stamps the spans and the caller (on the host) stamps t_stop and t_first. Worker
stages are measured on the worker clock only. The two legs that cross clocks, input_lag (caller stop to the worker's VAD end) and
to_caller (the worker's answer start to the caller's audio), are signed; only their sum is free of skew. A negative leg is
impossible without skew, so the turn is flagged and the report warns.

Filler vs answer: the worker's playout span carries synapse.turn.answer. A waiting line is spoken by code, is in
lines.FILLERS and never answers (common.TurnEvidence.answers), so its playout has answer false; the first playout with answer
true is the answer. On a hand-off turn the answer is the first answering playout after the fixed transfer line. The caller
hears one stream: its first loud audio is the filler when there is one, and the answer onset is the caller's own onset nearest
to the worker's answer start plus the turn's server-to-caller offset (else that sum, marked derived). The answer's TTS request
is the first one after the first token of the model request that feeds the answer, up to the answer's start."""
from scripts.perf.core import pct, split

MIN_N, MIN_N90 = 30, 10  # a p95 under 30 turns, a p90 under 10, is the maximum: not printed
GAP_S = 0.4  # s of caller-side quiet that separates two loud runs
NEAR_S = 0.4  # how far a caller onset may sit from the worker's answer start, offset-corrected, to be taken as it
SKEW_S = 0.05  # a cross-clock leg below -SKEW_S means the clocks disagree
STAGE_ORDER = ("input_lag", "eot_wait", "stt", "retrieval", "tool", "hook", "hook_with_search", "llm", "to_tts", "tts_ttfb", "tts_to_play", "other_speech", "to_caller")
MARKS = ("vad_end", "commit", "hook_end", "retr_start", "retr_end", "llm_req", "first_token", "tts_req", "tts_byte", "server_audio",
         "filler", "answer")


def onsets(times, gap=GAP_S):
    """Starts of the loud runs in sorted frame times: a frame more than `gap` after the one before opens a run."""
    out, last = [], None
    for t in sorted(times):
        if last is None or t - last > gap:
            out.append(round(t, 3))
        last = t
    return out


def _ulen(spans):
    total, hi = 0.0, None
    for s, e in sorted(spans):
        s = s if hi is None else max(s, hi)
        if e > s:
            total += e - s
            hi = e
    return total


def _claim(out, used, name, s, e, lo, hi):
    """Add to stage `name` the part of [s, e], inside [lo, hi], that no earlier stage already holds."""
    s, e = max(s, lo), min(e, hi)
    if e > s:
        before = _ulen(used)
        used.append((s, e))
        out[name] = out.get(name, 0.0) + _ulen(used) - before


def _first(spans, name):
    return next((x for x in spans if x["n"] == name), None)


def _no_search_span(turn, spans):
    return turn.get("class") == "knowledge" and _first(spans, "knowledge_search") is None


def _token(x):
    ft = x["a"].get("first_token_s")
    return None if ft is None else x["s"] + ft


def _answer(turn, play):
    """(answer playout, filler playout): the answer is the first playout marked answer, after the transfer line on a
    hand-off turn; the filler is the first playout marked not-an-answer before it."""
    answering = [x for x in play if x["a"].get("answer") is True]
    if turn.get("class") == "handoff" and (line := next((x for x in answering if x["a"].get("line") == "transfer"), None)):
        answering = [x for x in answering if x["s"] > line["s"] and "line" not in x["a"]] or answering
    ans = answering[0] if answering else None
    fill = next((x for x in play if x["a"].get("answer") is False and (ans is None or x["s"] < ans["s"])), None)
    return ans, fill


def _onset(turn, ans, first, srv0):
    """(answer time on the caller clock, source): first = no filler, client = a caller loud-run onset, derived = offset sum."""
    if ans is None:
        return None, None
    if ans["s"] == srv0:
        return turn["t_first"], "first"
    want = ans["s"] + turn["t_first"] - srv0  # server's first audio to the caller's first loud audio: transport and skew
    near = min(turn.get("segments") or [], key=lambda x: abs(x - want), default=None)
    return (near, "client") if near is not None and abs(near - want) <= NEAR_S else (want, "derived")


def _model_and_tts(spans, ans, srv0):
    """(live model requests, the one feeding the answer, the answer's TTS request): cancelled requests are neither. A feeder
    with no first token leaves the TTS request unknown (None): any earlier one may be a filler's."""
    end = ans["s"] if ans else srv0
    llms = [x for x in spans if x["n"] == "llm" and not x["a"].get("cancelled")]
    feeder = next((x for x in reversed(llms) if x["s"] <= end), None)
    token = _token(feeder) if feeder else None
    ttss = [x for x in spans if x["n"] == "tts" and x["s"] <= end]
    if feeder and token is None:
        return llms, feeder, None
    cand = [x for x in ttss if x["s"] >= token] if feeder else ttss[-1:]
    return llms, feeder, cand[0] if cand else None


def _marks(turn, parts):
    spans, llms, tts, byte = parts["spans"], parts["llms"], parts["tts"], parts["byte"]
    know, hook, eot = (_first(spans, k) for k in ("knowledge_search", "turn_hook", "eot_wait"))
    return {"vad_end": turn["vad_end"], "commit": eot["e"] if eot else None, "hook_end": hook["e"] if hook else None,
            "retr_start": know["s"] if know else None, "retr_end": know["e"] if know else None,
            "llm_req": llms[0]["s"] if llms else None, "first_token": _token(llms[0]) if llms else None,
            "tts_req": tts["s"] if tts else None, "tts_byte": byte, "server_audio": parts["srv0"],
            "filler": turn["t_first"] if parts["fill"] is not None else None, "answer": parts["answer"]}


def _stages(turn, parts):
    """Stage seconds: worker stages inside the worker's window [vad_end, answer start], none counted twice; the two
    cross-clock legs signed. Returns (stages, residual)."""
    spans, ans, tts, byte, feeder = parts["spans"], parts["ans"], parts["tts"], parts["byte"], parts["feeder"]
    lo, hi = turn["vad_end"], (ans["s"] if ans else parts["srv0"])
    out, used = {}, []
    claim = lambda name, s, e: _claim(out, used, name, s, e, lo, hi)  # noqa: E731
    for name, x in (("eot_wait", _first(spans, "eot_wait")), ("stt", _first(spans, "stt")), ("retrieval", _first(spans, "knowledge_search"))):
        if x:
            claim(name, x["s"], x["e"])
    for x in spans:
        if x["n"].startswith("tool "):
            claim("tool", x["s"], x["e"])
    if hook := _first(spans, "turn_hook"):  # a knowledge turn traced before the search had its own span: the search is in it
        claim("hook_with_search" if _no_search_span(turn, spans) else "hook", hook["s"], hook["e"])
    for x in spans:  # every request's whole generation, but the feeder's: its text after the first token is the to_tts leg
        if x["n"] == "llm":
            token = _token(x)
            claim("llm", x["s"], token if x is feeder and token is not None else x["e"])
    if feeder is not None and _token(feeder) is not None and tts is not None:
        claim("to_tts", _token(feeder), tts["s"])
    if tts is not None and byte is not None:
        claim("tts_ttfb", tts["s"], byte)
        claim("tts_to_play", byte, hi)
    for x in spans:  # the speech of earlier lines (a transfer line, a filler) and its synthesis hold their time too
        if (x["n"] == "tts" and x is not tts) or (x["n"] == "playout" and x is not ans):
            claim("other_speech", x["s"], x["e"])
    residual = (hi - lo) - sum(out.values())
    out["input_lag"] = lo - turn["t_stop"]
    out["to_caller"] = parts["target"] - hi
    return {k: round(out[k], 3) for k in STAGE_ORDER if k in out}, round(residual, 3)


def annotate(turn):
    """Sets turn['wf'] (marks as seconds from the caller's stop, stage seconds, residual, answer source, skew flag) and the
    flat answer_start, filler_start and residual, from turn['spans'], vad_end, t_stop, t_first and segments. Leaves a turn
    without stage spans, playout or a caller clock unchanged."""
    spans, t_stop = turn.get("spans"), turn.get("t_stop")
    if not spans or t_stop is None or turn.get("t_first") is None or turn.get("vad_end") is None:
        return
    spans = sorted(spans, key=lambda x: x["s"])
    play = [x for x in spans if x["n"] == "playout"]
    if not play:
        return
    ans, fill = _answer(turn, play)
    srv0 = play[0]["s"]
    answer, src = _onset(turn, ans, fill, srv0)
    llms, feeder, tts = _model_and_tts(spans, ans, srv0)
    byte = tts["s"] + tts["a"]["ttfb_s"] if tts and tts["a"].get("ttfb_s") is not None else None
    parts = {"spans": spans, "ans": ans, "fill": fill, "srv0": srv0, "answer": answer, "llms": llms, "feeder": feeder, "tts": tts,
             "byte": byte, "target": answer if answer is not None else turn["t_first"]}
    stages, residual = _stages(turn, parts)
    rel = lambda v: None if v is None else round(v - t_stop, 3)  # noqa: E731
    skew = min(stages["input_lag"], stages["to_caller"]) < -SKEW_S
    turn["wf"] = {"t_stop": t_stop, "marks": {k: rel(v) for k, v in _marks(turn, parts).items()}, "stages": stages, "residual": residual,
                  "answer_src": src, "skew": skew, "no_search_span": _no_search_span(turn, spans),
                  "search": (s := _first(spans, "knowledge_search")) and s["a"].get("search_from"),
                  "no_token": parts["feeder"] is not None and _token(parts["feeder"]) is None}
    turn["answer_start"], turn["filler_start"], turn["residual"] = rel(answer), rel(parts["fill"] and turn["t_first"]), residual


def _cell(xs, p):
    v = pct(xs, p)
    return "-" if v is None else f"{v:.2f}"


def _row(name, rows, key):
    xs = [t[key] for t in rows if isinstance(t.get(key), (int, float))]
    p90 = _cell(xs, 90) if len(xs) >= MIN_N90 else "n<10"
    p95 = _cell(xs, 95) if len(xs) >= MIN_N else "n<30"
    return f"| {name} | {_cell(xs, 50)} | {p90} | {p95} | {len(xs)} |"


def delay_arm(env):
    """The provider delay arm as declared (PERF_PROVIDER_DELAY_S). The provider contract carries no field saying what delay
    it applied, and a retrieval time says nothing (a real search takes longer than the delay anyway), so it is never verified."""
    raw = env.get("PERF_PROVIDER_DELAY_S")
    return f"declared {raw} s, not applied (provider does not report)" if raw else "none declared"


def section(res):
    """Markdown for the waterfall: commit, delay arm and held share, p50 / p90 / p95 per class, stage medians with the
    residual, one row per turn. A step with no waterfall data (analysed before it existed) says so. The arm env is in the
    step report above."""
    turns = [t for t in res.get("turns", []) if t.get("wf")]
    if not turns:
        return ("\n## Waterfall\nNo waterfall data in this step (it was analysed before the waterfall existed, or the turn spans were not "
                "read). Run `analyze` again with Langfuse up; the report then has it.\n")
    fast, hld = split(res)
    skewed = [t for t in turns if t["wf"]["skew"]]
    L = ["", "## Waterfall", f"Commit: {(res.get('meta') or {}).get('git') or 'not recorded'}. Provider delay arm: {delay_arm(res.get('env') or {})}.",
         f"Held turns: {len(hld)} of {len(fast) + len(hld)} ({len(hld) / max(1, len(fast) + len(hld)):.0%}); turns with a waterfall: {len(turns)}."]
    if skewed:
        L.append(f"WARNING: Clock skew suspected in {len(skewed)} of {len(turns)} turns (a cross-clock leg is negative, marked skew below): "
                 "input_lag and to_caller are unreliable alone, their sum is not.")
    if unsplit := [t for t in turns if t["wf"].get("no_search_span")]:
        know = sum(t.get("class") == "knowledge" for t in turns)
        L.append(f"WARNING: {len(unsplit)} of {know} knowledge turns have no search span (traced before knowledge_search, marked "
                 "no-search-span below): their search is inside hook_with_search, so retrieval and hook do not compare with runs that have it.")
    if no_token := [t for t in turns if t["wf"]["no_token"]]:
        L.append(f"WARNING: answering model request had no first_token_s in {len(no_token)} of {len(turns)} turns: its TTS stages are skipped.")
    L += ["Seconds from the caller's last sample. e2e_client = first loud audio (a filler counts). answer_start = first audio after the "
          "filler/answer boundary (answer == e2e_client when no filler). residual = time in the worker's window no span holds. "
          "p90 needs n >= 10 and p95 n >= 30 per class.", "", "### Per class", "| class / measure | p50 | p90 | p95 | n |", "|---|---|---|---|---|"]
    classes = [c for c in dict.fromkeys(t.get("class") for t in turns) if c]
    for cls in classes:
        rows = [t for t in turns if t.get("class") == cls]
        L += [f"| **{cls}** ({len(rows)} turns) | | | | |"] + [_row(f"{cls} {k}", rows, k) for k in ("e2e_client", "answer_start", "residual")]
    L += ["", "### Stage p50 per class (seconds)", "| class | " + " | ".join(STAGE_ORDER) + " | residual |", "|---|" + "---|" * (len(STAGE_ORDER) + 1)]
    for cls in classes:
        rows = [t for t in turns if t.get("class") == cls]
        cells = [_cell([t["wf"]["stages"][k] for t in rows if k in t["wf"]["stages"]], 50) for k in STAGE_ORDER]
        L.append(f"| {cls} | " + " | ".join(cells) + f" | {_cell([t['residual'] for t in rows], 50)} |")
    L += ["", "### Per turn (marks in seconds after the caller's last sample; t_stop is epoch seconds)",
          "| call/turn | class | t_stop | " + " | ".join(MARKS) + " | src | residual |", "|---|---|---|" + "---|" * (len(MARKS) + 2)]
    for t in turns:
        w = t["wf"]
        cells = ["-" if w["marks"][k] is None else f"{w['marks'][k]:.2f}" for k in MARKS]
        src = (w["answer_src"] or "-") + (" skew" if w["skew"] else "") + (" no-search-span" if w.get("no_search_span") else "") \
            + (f" search:{w['search']}" if w.get("search") else "")
        L.append(f"| {t.get('call')}/{t.get('turn')} | {t.get('class')} | {w['t_stop']:.3f} | " + " | ".join(cells) + f" | {src} | {w['residual']:.2f} |")
    return "\n".join(L) + "\n"
