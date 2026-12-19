"""Offline end-of-turn probe: runs the worker's own turn detector (livekit v1-mini, audio only) on synthetic caller lines,
with no stack and no LLM. It finds each prediction the way the library does: the silero VAD with the worker's settings
runs over the clip, and the first VAD window with 0.2 s of silence after speech snapshots the last 1.2 s of 16 kHz audio
(audio_recognition.py `_on_vad_event`, eot/transports.py `_LocalTransport.run_inference`). One prediction per pause; later
silence is never scored by the library, so the `p_at` columns are labelled as not used.

  .venv/bin/python -m scripts.perf.eot_probe run --out DIR [--tts-url https://127.0.0.1:8713/v1 --pki .pki/live/agent-client]
      [--voices say,am_echo,af_heart,bf_emma,am_michael] [--opus 32k --rows rows-opus.json] [--extra-wav results/perf/wavs/*.wav]
  .venv/bin/python -m scripts.perf.eot_probe report --out DIR [--rows rows-opus.json]
  .venv/bin/python -m scripts.perf.eot_probe export --out DIR --dest WAVDIR [--voice am_echo --pauses 1.2,1.7,2.2]
  .venv/bin/python -m scripts.perf.eot_probe selfcheck

Speech comes from macOS `say` (the load ramp's caller voice) and the Kokoro server; WAVs are cached in DIR/wav, so a rerun
on the same cache gives the same numbers. Results: DIR/rows.json and the tables on stdout. TTS voices are not real callers.
"""
import argparse
import asyncio
import json
import ssl
import subprocess
import sys
import urllib.request
from pathlib import Path

import numpy as np

RATE = 16000  # the detector's and the VAD's rate: no resampler, whose dither would make reruns differ (`via_resampler`)
EOT_WINDOW = 19200  # 1.2 s at 16 kHz: livekit.local_inference.EOT_MAX_SAMPLES and transports._CLIENT_BUFFER_SECONDS
PREDICT_SILENCE = 0.2  # eot/base.py MIN_SILENCE_DURATION_MS
VAD_MIN_SILENCE = 0.40  # synapse/workers/common.py VAD_MIN_SILENCE
VAD_PREFIX_PADDING = 0.5  # synapse/workers/common.py VAD_PREFIX_PADDING
SILENCES = (0.2, 0.3, 0.6, 1.0, 1.5, 2.0)
PAUSES = (0.3, 0.6, 1.0, 2.0)  # spliced for real; the score at a pause does not depend on its length past the VAD's end
CUT_AT = (0.5, 0.8, 1.2, 1.7, 2.2, 2.7)  # pause lengths the cut-off columns are computed for: none equals a ceiling (a race)
THRESHOLDS = (0.15, 0.20, 0.25, 0.30, 0.36, 0.45, 0.50)
CEILINGS = (1.5, 2.0, 2.5)
FLOORS = (0.3, 0.45, 0.6)  # min_delay

FINISHED = [
    "Yes.", "No.", "Yes, please.", "No, thank you.", "That's right.", "Correct.", "Okay.", "Sure.",
    "I lost my card.", "My card was stolen.", "I want to check my balance.", "What's my balance?",
    "My card ending one two three four.", "It's four five six seven.", "My name is Ana Silva.", "Ana.",
    "My date of birth is the third of May, nineteen eighty.", "Twenty five pounds.", "Two hundred.",
    "Can you block my card?", "How do I reset my PIN?", "When does the branch open?",
    "I'd like to speak to someone.", "Can I talk to a person?", "I want to report a fraud.",
    "There's a payment I don't recognise.", "I didn't make that payment.", "Please cancel it.",
    "Send me a new card.", "To my home address.", "The one on file.", "Yes, that's my address.",
    "Is this Synapse?", "How old do I have to be to open a current account?", "What can you help me with today?",
    "Am I verified on this call?", "How many times a year can I use the airport lounge?",
    "When does the airport branch open?", "I want to open a savings account.", "What's the interest rate?",
    "Can I increase my overdraft?", "That's all, thanks.", "No, that's everything.", "Goodbye.",
    "My customer ID is C two zero zero one.", "The last transaction.",
]
# "|" marks the caller's pause; the comma before it makes the one-synthesis variant pause there too
UNFINISHED = [
    ("hesitation", "I'd like to, um, | check my balance."),
    ("hesitation", "I want to, uh, | report my card."),
    ("hesitation", "My card was, um, | stolen yesterday."),
    ("hesitation", "Can you, um, | tell me the opening hours?"),
    ("hesitation", "I think, | I think it was last Tuesday."),
    ("hesitation", "The payment was for, uh, | about fifty pounds."),
    ("hesitation", "My name is, | Ana Silva."),
    ("hesitation", "I need to, | let me see, block my card."),
    ("trailing", "I lost my card and, | I need a new one."),
    ("trailing", "I checked my account and, | there's a payment I don't know."),
    ("trailing", "So, | what can I do about it?"),
    ("trailing", "I was wondering if, | you could help me."),
    ("trailing", "It's for my savings account, but, | the other one too."),
    ("trailing", "I'd like to know, because, | I was charged twice."),
    ("digits", "Four five six, | seven eight."),
    ("digits", "My card ends in one two, | three four."),
    ("digits", "It's C two zero, | zero one."),
    ("digits", "The amount was one hundred, | and twenty."),
]


def tts(text: str, voice: str, cache: Path, url: str | None, pki: Path | None) -> np.ndarray:
    """int16 mono at RATE, cached per (voice, text)."""
    key = "".join(c if c.isalnum() else "_" for c in text)[:80]
    path = cache / voice / f"{key}.wav"
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        raw = path.with_suffix(".src")
        if voice == "say":
            subprocess.run(["say", "-o", str(raw.with_suffix(".aiff")), text], check=True)
            raw = raw.with_suffix(".aiff")
        else:
            if not url:
                sys.exit("a Kokoro voice needs --tts-url")
            ctx = None
            if url.startswith("https"):
                ctx = ssl.create_default_context(cafile=str(pki / "ca.crt"))
                ctx.load_cert_chain(str(pki / "tls.crt"), str(pki / "tls.key"))
            body = json.dumps({"model": "mlx-community/Kokoro-82M-bf16", "input": text, "voice": voice,
                               "response_format": "wav"}).encode()
            req = urllib.request.Request(url + "/audio/speech", body, {"content-type": "application/json"})
            raw.write_bytes(urllib.request.urlopen(req, timeout=120, context=ctx).read())
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(raw), "-ar", str(RATE), "-ac", "1", str(path)],
                       check=True)
        raw.unlink()
    return read_wav(path)


def read_wav(path: Path) -> np.ndarray:
    out = subprocess.run(["ffmpeg", "-loglevel", "error", "-i", str(path), "-f", "s16le", "-ar", str(RATE), "-ac", "1",
                          "-"], check=True, capture_output=True).stdout
    return np.frombuffer(out, np.int16)


def trim(a: np.ndarray) -> np.ndarray:
    """Speech without the synthesizer's lead and tail, 20 ms margin, so the inserted silence is the only silence."""
    loud = np.flatnonzero(np.abs(a.astype(np.int32)) > 0.02 * np.abs(a.astype(np.int32)).max(initial=1))
    if not loud.size:
        return a
    m = int(0.02 * RATE)
    return a[max(0, loud[0] - m):loud[-1] + m]


def zeros(seconds: float) -> np.ndarray:
    return np.zeros(int(round(seconds * RATE)), np.int16)


OPUS = None  # bitrate such as "32k": every clip goes through an Opus encode and decode first, like WebRTC audio


def channel(a: np.ndarray) -> np.ndarray:
    if not OPUS:
        return a
    ff = ["ffmpeg", "-loglevel", "error"]
    enc = subprocess.run(ff + ["-f", "s16le", "-ar", str(RATE), "-ac", "1", "-i", "-", "-c:a", "libopus", "-b:a", OPUS,
                               "-application", "voip", "-f", "ogg", "-"], input=a.tobytes(), capture_output=True,
                         check=True).stdout
    out = subprocess.run(ff + ["-i", "-", "-f", "s16le", "-ar", str(RATE), "-ac", "1", "-"], input=enc,
                         capture_output=True, check=True).stdout
    return np.frombuffer(out, np.int16)[:len(a)]


def via_resampler(a: np.ndarray, rate: int = 48000) -> np.ndarray:
    """`a` up to `rate` and back through the detector stream's resampler (rtc.AudioResampler QUICK, eot/base.py
    `_resample_audio_frame`), as when the room audio is not 16 kHz. Its output differs by 1 to 2 LSB from run to run."""
    from livekit import rtc

    def through(x: np.ndarray, src: int, dst: int) -> np.ndarray:
        r = rtc.AudioResampler(input_rate=src, output_rate=dst, num_channels=1, quality=rtc.AudioResamplerQuality.QUICK)
        out, step = [], src // 100
        for i in range(0, len(x), step):
            out += [np.frombuffer(bytes(f.data), np.int16) for f in r.push(rtc.AudioFrame(x[i:i + step].tobytes(), src, 1,
                                                                                          len(x[i:i + step])))]
        out += [np.frombuffer(bytes(f.data), np.int16) for f in r.flush()]
        return np.concatenate(out)
    return through(through(a, RATE, rate), rate, RATE)


_EOT = None
_VAD = None


def eot(pcm16: np.ndarray) -> float:
    global _EOT
    if _EOT is None:
        from livekit.local_inference import EOT
        _EOT = EOT()
    return float(_EOT.predict(np.ascontiguousarray(pcm16[-EOT_WINDOW:])))


async def _vad_events(a: np.ndarray):
    from livekit import rtc
    from livekit.agents import vad as lkvad
    from livekit.plugins import silero
    global _VAD
    if _VAD is None:  # the worker's VAD (common.py prewarm); each stream starts from fresh model state
        _VAD = silero.VAD.load(prefix_padding_duration=VAD_PREFIX_PADDING, min_silence_duration=VAD_MIN_SILENCE)
    stream = _VAD.stream()
    step = RATE // 100
    for i in range(0, len(a), step):
        chunk = a[i:i + step]
        stream.push_frame(rtc.AudioFrame(chunk.tobytes(), RATE, 1, len(chunk)))
    stream.end_input()
    out = []
    async for ev in stream:
        if ev.type in (lkvad.VADEventType.START_OF_SPEECH, lkvad.VADEventType.INFERENCE_DONE,
                       lkvad.VADEventType.END_OF_SPEECH):
            out.append((ev.type.name, ev.samples_index, ev.raw_accumulated_silence, ev.raw_accumulated_speech))
    await stream.aclose()
    return out


def decisions(a: np.ndarray) -> list[dict]:
    """Each VAD end of speech with the prediction the library would use for it (audio_recognition.py 1466-1536)."""
    speaking, pending, out = False, None, []
    for kind, idx, silence, speech in asyncio.run(_vad_events(a)):
        if kind == "START_OF_SPEECH":
            speaking, pending = True, None
        elif kind == "INFERENCE_DONE":
            if speech > 0 and speaking and pending is not None:
                pending = None  # new speech cancels the request
            if silence >= PREDICT_SILENCE and speaking and pending is None:
                pending = {"at": idx / RATE, "p": eot(a[:idx])}
        elif kind == "END_OF_SPEECH":
            out.append({"eos": idx / RATE, **(pending or {"at": None, "p": None})})
            speaking, pending = False, None
    return out


def finished_row(voice: str, text: str, speech: np.ndarray) -> dict:
    lead = zeros(0.3)
    clip = channel(np.concatenate([lead, speech, zeros(2.5)]))
    end = (len(lead) + len(speech)) / RATE
    d = decisions(clip)
    p_at = {str(s): round(eot(clip[:int((end + s) * RATE)]), 4) for s in SILENCES}
    last = d[-1] if d else {"p": None, "at": None, "eos": None}
    return {"set": "finished", "voice": voice, "text": text, "p": last["p"],
            "snap_after_end": None if last["at"] is None else round(last["at"] - end, 3),
            "eos_lag": None if last["eos"] is None else round(last["eos"] - end, 3),
            "mid_eos": [round(x["p"], 4) for x in d[:-1] if x["p"] is not None], "p_at_not_used": p_at}


def gap_near(a: np.ndarray, target: int) -> tuple[int, int] | None:
    """The quiet run (>= 40 ms) starting nearest `target` samples in, within 30%: where one synthesis paused at the marked
    comma. `target` is the length of the same words synthesized alone; no run that close means no split."""
    hop = RATE // 100
    env = np.array([np.abs(a[i:i + hop].astype(np.int32)).max(initial=0) for i in range(0, len(a), hop)])
    quiet = env < 0.05 * env.max(initial=1)
    runs, start = [], None
    for i, q in enumerate(np.append(quiet, False)):
        if q and start is None:
            start = i
        elif not q and start is not None:
            if i - start >= 4:
                runs.append((start * hop, i * hop))
            start = None
    best = min(runs, key=lambda r: abs(r[0] - target), default=None)
    return best if best and abs(best[0] / target - 1) <= 0.3 else None


def split(text: str, say) -> dict:
    """{variant: (speech before the pause, speech after)}: the halves synthesized apart, and one synthesis cut at its pause."""
    pre, post = (s.strip() for s in text.split("|"))
    variants = {"fragments": (trim(say(pre)), trim(say(post)))}
    whole = trim(say(f"{pre} {post}"))
    if g := gap_near(whole, len(variants["fragments"][0])):
        variants["one_synthesis"] = (whole[:g[0]], whole[g[1]:])
    return variants


def unfinished_rows(voice: str, kind: str, text: str, say) -> list[dict]:
    rows = []
    for variant, (a, b) in split(text, say).items():
        for pause in PAUSES:
            lead = zeros(0.3)
            clip = channel(np.concatenate([lead, a, zeros(pause), b, zeros(1.5)]))
            t0, t1 = (len(lead) + len(a)) / RATE, (len(lead) + len(a)) / RATE + pause
            d = decisions(clip)
            at_pause = [x for x in d if t0 <= x["eos"] <= t1 + 0.1]
            rows.append({"set": "unfinished", "kind": kind, "variant": variant, "voice": voice, "text": text,
                         "pause": pause, "eos_in_pause": bool(at_pause),
                         "p": at_pause[0]["p"] if at_pause else None,
                         "eos_lag": round(at_pause[0]["eos"] - t0, 3) if at_pause else None,
                         "early_eos_p": [round(x["p"], 4) for x in d if x["eos"] < t0 and x["p"] is not None]})
    return rows


def run(args) -> None:
    global OPUS
    OPUS = args.opus
    out = Path(args.out)
    cache = out / "wav"
    pki = Path(args.pki) if args.pki else None
    rows = []
    for voice in args.voices.split(","):
        say = lambda t, v=voice: tts(t, v, cache, args.tts_url, pki)  # noqa: E731
        for text in FINISHED:
            rows.append(finished_row(voice, text, trim(say(text))))
        for kind, text in UNFINISHED:
            rows += unfinished_rows(voice, kind, text, say)
        print(f"{voice}: done", file=sys.stderr)
    for w in args.extra_wav or []:
        rows.append(finished_row("say-ramp", Path(w).stem, trim(read_wav(Path(w)))))
    (out / args.rows).write_text(json.dumps(rows, indent=1))
    print(report(rows))


def _fmt(x: float) -> str:
    return f"{x:.2f}"


def _share(ps, t) -> str:
    return f"{(np.asarray(ps) >= t).mean():.0%}"


def _commit(p: float, lag: float, t: float, floor: float, ceiling: float) -> float:
    """Seconds after the caller stops until the turn commits: the delay the score picks, never before the VAD's end."""
    return max(floor if p >= t else ceiling, lag)


def _options(fin, unf, variant, ts, floors, lines) -> None:
    cases = [r for r in unf if r["variant"] == variant and r["pause"] == 1.0 and r["kind"] != "digits"]
    lines += ["", f"wait = mean s from the caller stopping to the commit, finished lines; cut@P = share of {len(cases)} "
              f"hesitation/trailing pauses ({variant}) the agent answers into when the caller pauses P s", "",
              "| threshold | min_delay | max_delay | wait mean | waiting max | " + " | ".join(f"cut@{c}" for c in CUT_AT)
              + " |", "|---" * (5 + len(CUT_AT)) + "|"]
    for t in ts:
        for floor in floors:
            for m in CEILINGS:
                wait = np.mean([_commit(r["p"], r["eos_lag"], t, floor, m) for r in fin])
                held = np.mean([r["p"] < t for r in fin])
                cuts = [np.mean([c > _commit(r["p"], r["eos_lag"], t, floor, m) for r in cases]) for c in CUT_AT]
                lines.append(f"| {t} | {floor} | {m} | {_fmt(wait)} | {held:.0%} | " + " | ".join(f"{x:.0%}" for x in cuts)
                             + " |")


def report(rows: list[dict]) -> str:
    fin = [r for r in rows if r["set"] == "finished" and r["p"] is not None]
    unf = [r for r in rows if r["set"] == "unfinished" and r["p"] is not None]
    lines = [f"finished lines scored: {len(fin)} (no VAD end: {sum(r['set'] == 'finished' and r['p'] is None for r in rows)}); "
             f"VAD end after the last word: median {_fmt(np.median([r['eos_lag'] for r in fin]))} s",
             "", "## finished: share called done at the library's one prediction (0.2 s of silence)", "",
             "| voice | n | p min | p median | p max | " + " | ".join(f"p>={t}" for t in THRESHOLDS) + " |",
             "|---" * (5 + len(THRESHOLDS)) + "|"]
    for voice in sorted({r["voice"] for r in fin}) + ["all"]:
        ps = np.array([r["p"] for r in fin if voice in ("all", r["voice"])])
        lines.append(f"| {voice} | {len(ps)} | {_fmt(ps.min())} | {_fmt(np.median(ps))} | {_fmt(ps.max())} | "
                     + " | ".join(_share(ps, t) for t in THRESHOLDS) + " |")
    lines += ["", "## finished: mean p by trailing silence (NOT used by the library, descriptive only)", "",
              "| silence s | " + " | ".join(str(s) for s in SILENCES) + " |", "|---" * (1 + len(SILENCES)) + "|",
              "| mean p | " + " | ".join(_fmt(np.mean([r["p_at_not_used"][str(s)] for r in fin])) for s in SILENCES) + " |"]
    short = [r for r in rows if r["set"] == "unfinished" and r["pause"] < VAD_MIN_SILENCE]
    lines += ["", f"pauses under the VAD's {VAD_MIN_SILENCE} s: {sum(r['eos_in_pause'] for r in short)} of {len(short)} "
              "ended speech (the rest can never be cut)"]
    for variant in ("one_synthesis", "fragments"):
        rs = [r for r in unf if r["variant"] == variant]
        if not rs:
            continue
        by = {}
        for r in rs:
            by.setdefault((r["voice"], r["text"]), []).append(r["p"])
        spread = max(max(v) - min(v) for v in by.values())
        lines += ["", f"## unfinished ({variant}): share the model calls done at the pause", "",
                  f"cases {len(by)}; score spread across spliced pauses 0.6 to 2.0 s: {spread:.3f}", "",
                  "| kind | n | p median | " + " | ".join(f"p>={t}" for t in THRESHOLDS) + " |",
                  "|---" * (3 + len(THRESHOLDS)) + "|"]
        for kind in ("hesitation", "trailing", "digits", "all"):
            ps = [r["p"] for r in rs if r["pause"] == 1.0 and kind in ("all", r["kind"])]
            if ps:
                lines.append(f"| {kind} | {len(ps)} | {_fmt(np.median(ps))} | " + " | ".join(_share(ps, t) for t in THRESHOLDS)
                             + " |")
    for variant in ("one_synthesis", "fragments"):
        lines += ["", f"## options ({variant}): threshold and ceiling, min_delay 0.3"]
        _options(fin, unf, variant, (0.25, 0.30, 0.36, 0.45), (0.3,), lines)
        lines += ["", f"## options ({variant}): min_delay, threshold 0.36"]
        _options(fin, unf, variant, (0.36,), FLOORS[1:], lines)
    lines += ["", "## dynamic mode: the floor it learns (endpointing.py DynamicEndpointing, alpha 0.9, 0.3 / 2.5)", "",
              "| caller behaviour | after 1 | after 3 | after 10 | max_delay |", "|---|---|---|---|---|"]
    for name, floors, ceiling in dynamic_floors():
        lines.append(f"| {name} | " + " | ".join(_fmt(floors[i]) for i in (0, 2, 9)) + f" | {ceiling} |")
    return "\n".join(lines)


def dynamic_floors(n: int = 10):
    """The library's DynamicEndpointing fed scripted timestamps: what min_delay becomes; max_delay never moves."""
    from livekit.agents.voice.endpointing import DynamicEndpointing
    out = []
    for name, pause, interrupt in (("no mid-turn pauses", None, False), ("one 0.6 s mid-turn pause per turn", 0.6, False),
                                   ("one 1.0 s mid-turn pause per turn", 1.0, False),
                                   ("resumes 0.2 s into each reply (0.5 s after stopping)", None, True)):
        e, t, floors = DynamicEndpointing(min_delay=0.3, max_delay=2.5, alpha=0.9), 0.0, []
        for _ in range(n):
            e.on_start_of_speech(t)
            e.on_end_of_speech(t + 1.5)
            t += 1.5
            if pause:  # the caller resumes before the turn commits: no agent speech between
                e.on_start_of_speech(t + pause)
                e.on_end_of_speech(t + pause + 1.0)
                t += pause + 1.0
            if interrupt:
                e.on_start_of_agent_speech(t + 0.5)
                e.on_start_of_speech(t + 0.7, overlapping=True)
                e.on_end_of_speech(t + 1.5, interruption=True)
                e.on_end_of_agent_speech(t + 1.6)
                t += 1.5
            e.on_start_of_agent_speech(t + 0.5)
            e.on_end_of_agent_speech(t + 3.0)
            t += 4.0
            floors.append(e.min_delay)
        out.append((name, floors, e.max_delay))
    return out


def selfcheck() -> None:
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:  # silero ignores tones, so the check needs speech: macOS `say`
        speech = trim(tts("I lost my card.", "say", Path(tmp), None, None))
    clip = np.concatenate([zeros(0.3), speech, zeros(1.5)])
    end = 0.3 + len(speech) / RATE
    d = decisions(clip)
    assert len(d) == 1, d
    assert d[0]["at"] is not None and end + 0.2 <= d[0]["at"] <= end + 0.45, (end, d)  # 0.2 s of VAD silence + hangover
    assert end + VAD_MIN_SILENCE <= d[0]["eos"] <= end + 0.7 and d[0]["eos"] > d[0]["at"], (end, d)
    assert decisions(clip) == d  # same input, same decision and score
    idx = int(d[0]["at"] * RATE)
    jitter = [eot(via_resampler(clip)[:idx]) for _ in range(8)]
    print("selfcheck ok", d[0], f"resampler jitter on that snapshot: {min(jitter):.3f} to {max(jitter):.3f}")


def export(args) -> None:
    """Hesitation and trailing lines as caller WAVs (wav_caller.py input), the pause spliced at P s: the cut-off side of a
    live A/B, which the ramp's finished lines never exercise."""
    import wave
    dest = Path(args.dest)
    dest.mkdir(parents=True, exist_ok=True)
    say = lambda t: tts(t, args.voice, Path(args.out) / "wav", args.tts_url, Path(args.pki) if args.pki else None)  # noqa: E731
    for i, (kind, text) in enumerate(UNFINISHED):
        if kind == "digits":
            continue
        v = split(text, say)
        a, b = v.get("one_synthesis") or v["fragments"]
        for pause in (float(x) for x in args.pauses.split(",")):
            with wave.open(str(dest / f"{kind}-{i:02d}-{pause:.1f}s.wav"), "wb") as w:
                w.setnchannels(1), w.setsampwidth(2), w.setframerate(RATE)
                w.writeframes(np.concatenate([a, zeros(pause), b]).tobytes())
    print(f"wrote {dest}")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("--out", required=True)
    r.add_argument("--voices", default="say,am_echo,af_heart,bf_emma,am_michael")
    r.add_argument("--tts-url", default=None)
    r.add_argument("--pki", default=None, help="client cert folder (ca.crt, tls.crt, tls.key) for an https --tts-url")
    r.add_argument("--opus", default=None, help="Opus bitrate (e.g. 32k) to pass every clip through, as WebRTC does")
    r.add_argument("--rows", default="rows.json", help="result file name under --out")
    r.add_argument("--extra-wav", nargs="*", help="finished caller WAVs to score as they are, e.g. results/perf/wavs/*.wav")
    rep = sub.add_parser("report")
    rep.add_argument("--out", required=True)
    rep.add_argument("--rows", default="rows.json")
    x = sub.add_parser("export")
    x.add_argument("--out", required=True, help="the run's folder: its WAV cache is reused")
    x.add_argument("--dest", required=True)
    x.add_argument("--voice", default="am_echo")
    x.add_argument("--pauses", default="1.2,1.7,2.2")
    x.add_argument("--tts-url", default=None)
    x.add_argument("--pki", default=None)
    sub.add_parser("selfcheck")
    args = ap.parse_args()
    if args.cmd == "run":
        run(args)
    elif args.cmd == "export":
        export(args)
    elif args.cmd == "report":
        print(report(json.loads((Path(args.out) / args.rows).read_text())))
    else:
        selfcheck()


if __name__ == "__main__":
    main()
