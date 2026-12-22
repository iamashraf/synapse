"""Per-turn waterfall of the voice load ramp: where each second between the caller's last sample and the first answer audio went.

Pure, no stack: tests/test_perf_waterfall.py covers it. `annotate` reads one joined turn (its Langfuse stage spans from
traces.rows_from_turns plus the caller's own clock) and `section` renders the report block.

Filler vs answer: the worker's playout span carries synapse.turn.answer. A waiting line is spoken by code, is in
lines.FILLERS and never answers (common.TurnEvidence.answers), so its playout has answer false; the first playout with answer
true is the answer. The caller hears one stream: its first loud audio is the filler when there is one, and the answer onset is
the caller's own onset nearest to the worker's answer start plus the turn's server-to-caller offset (else that sum, marked derived)."""
from scripts.perf.core import pct, split

MIN_N = 30  # a p95 under this many turns is the maximum: not printed
GAP_S = 0.4  # s of caller-side quiet that separates two loud runs
NEAR_S = 0.4  # how far a caller onset may sit from the worker's answer start, offset-corrected, to be taken as it
STAGE_ORDER = ("input_lag", "eot_wait", "stt", "retrieval", "tool", "hook", "llm", "to_tts", "tts_ttfb", "tts_to_play", "to_caller")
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


def annotate(turn):
    """Sets turn['wf'] (marks as seconds from the caller's stop, stage seconds, residual, answer source) and the flat
    answer_start, filler_start and residual, from turn['spans'], turn['vad_end'], t_stop, t_first and segments. Leaves a turn
    without stage spans, or without a caller clock, unchanged."""
    spans, t_stop, t_first = turn.get("spans"), turn.get("t_stop"), turn.get("t_first")
    if not spans or t_stop is None or t_first is None or turn.get("vad_end") is None:
        return
    spans = sorted(spans, key=lambda x: x["s"])
    play = [x for x in spans if x["n"] == "playout"]
    if not play:
        return
    ans = next((x for x in play if x["a"].get("answer") is True), None)
    fill = next((x for x in play if x["a"].get("answer") is False and (ans is None or x["s"] < ans["s"])), None)
    srv0 = play[0]["s"]
    offset = t_first - srv0  # server's first audio to the caller's first loud audio: transport, buffering, clock skew
    if ans is None or ans is play[0]:
        answer, src = (t_first, "first") if ans is not None else (None, None)
    else:
        want = ans["s"] + offset
        near = min(turn.get("segments") or [], key=lambda x: abs(x - want), default=None)
        answer, src = (near, "client") if near is not None and abs(near - want) <= NEAR_S else (want, "derived")
    target = answer if answer is not None else t_first
    llms = [x for x in spans if x["n"] == "llm"]
    ttfts = lambda x: x["s"] + x["a"]["first_token_s"] if x["a"].get("first_token_s") is not None else None
    cand = [x for x in spans if x["n"] == "tts" and (fill is None or x["s"] >= fill["s"])]
    tts = cand[0] if cand else None
    byte = tts["s"] + tts["a"]["ttfb_s"] if tts and tts["a"].get("ttfb_s") is not None else None
    feeder = next((x for x in reversed(llms) if tts is None or x["s"] <= tts["s"]), None)
    know, hook, eot, stt = (_first(spans, k) for k in ("knowledge", "turn_hook", "eot_wait", "stt"))
    tools = [x for x in spans if x["n"].startswith("tool ")]
    marks = {"vad_end": turn["vad_end"], "commit": eot["e"] if eot else None, "hook_end": hook["e"] if hook else None,
             "retr_start": know["s"] if know else None, "retr_end": know["e"] if know else None,
             "llm_req": llms[0]["s"] if llms else None, "first_token": ttfts(llms[0]) if llms else None,
             "tts_req": tts["s"] if tts else None, "tts_byte": byte, "server_audio": srv0,
             "filler": t_first if fill is not None else None, "answer": answer}
    out, used, lo = {}, [], t_stop
    claim = lambda name, s, e: _claim(out, used, name, s, e, lo, target)
    claim("input_lag", t_stop, turn["vad_end"])
    if eot:
        claim("eot_wait", eot["s"], eot["e"])
    if stt:
        claim("stt", stt["s"], stt["e"])
    if know:
        claim("retrieval", know["s"], know["e"])
    for x in tools:
        claim("tool", x["s"], x["e"])
    if hook:
        claim("hook", hook["s"], hook["e"])
    for x in llms:
        if ttfts(x) is not None:
            claim("llm", x["s"], ttfts(x))
    if feeder is not None and ttfts(feeder) is not None and tts is not None:
        claim("to_tts", ttfts(feeder), tts["s"])
    if tts is not None and byte is not None:
        claim("tts_ttfb", tts["s"], byte)
        claim("tts_to_play", byte, ans["s"] if ans else srv0)
    claim("to_caller", ans["s"] if ans else srv0, target)
    residual = (target - t_stop) - sum(out.values())
    rel = lambda v: None if v is None else round(v - t_stop, 3)
    turn["wf"] = {"t_stop": t_stop, "marks": {k: rel(v) for k, v in marks.items()}, "stages": {k: round(out[k], 3) for k in STAGE_ORDER if k in out},
                  "residual": round(residual, 3), "answer_src": src}
    turn["answer_start"] = rel(answer)
    turn["filler_start"] = rel(marks["filler"])
    turn["residual"] = round(residual, 3)


def _cell(xs, p):
    v = pct(xs, p)
    return "-" if v is None else f"{v:.2f}"


def _row(name, cls_turns, key):
    xs = [t[key] for t in cls_turns if isinstance(t.get(key), (int, float))]
    p95 = _cell(xs, 95) if len(xs) >= MIN_N else "n<30"
    return f"| {name} | {_cell(xs, 50)} | {_cell(xs, 90)} | {p95} | {len(xs)} |"


def section(res):
    """Markdown for the waterfall: arm and held share, p50 / p90 / p95 per class, stage medians with the residual, one row
    per turn. A step with no waterfall data (analysed before it existed) says so."""
    turns = [t for t in res.get("turns", []) if t.get("wf")]
    if not turns:
        return ("\n## Waterfall\nNo waterfall data in this step (it was analysed before the waterfall existed, or the turn spans were not "
                "read). Run `analyze` again with Langfuse up; the report then has it.\n")
    env = res.get("env") or {}
    fast, hld = split(res)
    delay = env.get("PERF_PROVIDER_DELAY_S")
    L = ["", "## Waterfall", f"Arm env: {env or 'not recorded'}. Commit: {(res.get('meta') or {}).get('git') or 'not recorded'}. "
         f"Provider delay arm: {delay + ' s' if delay else 'none recorded'}.",
         f"Held turns: {len(hld)} of {len(fast) + len(hld)} ({len(hld) / max(1, len(fast) + len(hld)):.0%}); turns with a waterfall: {len(turns)}.",
         "Seconds from the caller's last sample. e2e_client = first loud audio (a filler counts). answer_start = first audio after the "
         "filler/answer boundary (answer == e2e_client when no filler). residual = answer_start minus the stages below. p95 needs n >= 30 per class.", "",
         "### Per class", "| class / measure | p50 | p90 | p95 | n |", "|---|---|---|---|---|"]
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
        L.append(f"| {t.get('call')}/{t.get('turn')} | {t.get('class')} | {w['t_stop']:.3f} | " + " | ".join(cells) + f" | {w['answer_src'] or '-'} | {w['residual']:.2f} |")
    return "\n".join(L) + "\n"
