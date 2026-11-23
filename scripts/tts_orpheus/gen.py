"""Orpheus narrator: gen.py <narration.json> <out dir>. Run by run.sh with the venv outside the repo.
Per sentence: generate, local whisper check (re-roll with another seed below ASR_MIN), trim in-clip silence, speed up.
Per line: join with the Kokoro gaps, highpass, light compression, two-pass loudnorm to -18 LUFS, limiter, 30 ms fades. Writes <id>.wav, durations.json, report.json."""
import sys, os, re, json, time, difflib, subprocess, pathlib
import numpy as np, soundfile as sf, mlx.core as mx
from mlx_audio.tts.utils import load_model
import mlx_whisper

HERE = pathlib.Path(__file__).parent
src, out = pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2])
VOICE = os.environ.get("NARRATOR_VOICE", "tara")
SPEED = float(os.environ.get("NARRATOR_SPEED", "1.05"))  # atempo factor on top of the trimmed clip
ASR_MIN, REROLLS = float(os.environ.get("ASR_MIN", "0.85")), int(os.environ.get("ASR_REROLLS", "2"))
ASR = "mlx-community/whisper-small-mlx"
tmp = out / ".tmp"; tmp.mkdir(parents=True, exist_ok=True)

hints = [l.split("\t") for l in (HERE / "pronounce.txt").read_text().splitlines() if l.strip() and not l.startswith("#")]
def spoken(t):
    for w, s in hints: t = re.sub(rf"\b{re.escape(w)}\b", s, t, flags=re.I)
    return t
norm = lambda s: re.sub(r"[^a-z0-9]", "", s.lower())  # letters only, so "I D" and "id" compare equal
sim = lambda a, b: difflib.SequenceMatcher(None, norm(a), norm(b)).ratio()
def ff(*a): subprocess.run(["ffmpeg", "-y", "-loglevel", "error", *a], check=True)
def lufs(p):
    r = subprocess.run(["ffmpeg", "-nostats", "-i", str(p), "-af", "ebur128", "-f", "null", "-"], capture_output=True, text=True).stderr
    return float(re.findall(r"I:\s+(-?[\d.]+) LUFS", r)[-1])

lines = json.loads(src.read_text())
rows = []  # (line index, sentence index, pause after, text)
for li, l in enumerate(lines):
    ss = [x.strip() for x in re.findall(r"[^.?!]+[.?!]*", re.sub(r"\s+", " ", l["text"]).strip()) if x.strip()]
    rows += [(li, i, 0 if i == len(ss) - 1 else 0.8 if s.endswith("?") else 0.45, s) for i, s in enumerate(ss)]

t0 = time.time(); model = load_model("mlx-community/orpheus-3b-0.1-ft-bf16"); print("load s", round(time.time() - t0, 1), flush=True)
def render(text, seed):
    mx.random.seed(seed)
    parts = [np.array(r.audio, dtype=np.float32).reshape(-1) for r in model.generate(text, voice=VOICE, temperature=0.6)]
    return np.concatenate(parts)

TRIM = "silenceremove=start_periods=1:start_threshold=-40dB:start_silence=0.05"
sent = {}  # line index -> [(wav, pause, score, rerolls)]
for li, si, pause, text in rows:
    best = None
    for k in range(REROLLS + 1):
        a = render(spoken(text), si * 7 + k * 1000)
        p = tmp / f"{lines[li]['id']}-{si}.wav"; sf.write(p, a, model.sample_rate)
        heard = mlx_whisper.transcribe(str(p), path_or_hf_repo=ASR, language="en")["text"]
        s = sim(spoken(text), heard)
        print(f"{lines[li]['id']}[{si}] try {k} sim {s:.2f} {heard.strip()[:70]!r}", flush=True)
        if best is None or s > best[0]: best = (s, a, k)
        if s >= ASR_MIN: break
    s, a, k = best
    p = tmp / f"{lines[li]['id']}-{si}.best.wav"; sf.write(p, a, model.sample_rate)
    # trim lead, trail and long in-clip pauses (keep 0.3 s of any pause over 0.5 s), then speed up
    ff("-i", str(p), "-af", f"{TRIM},areverse,{TRIM},areverse,silenceremove=stop_periods=-1:stop_duration=0.5:stop_threshold=-40dB:stop_silence=0.3,atempo={SPEED}", str(tmp / f"{lines[li]['id']}-{si}.t.wav"))
    sent.setdefault(li, []).append((tmp / f"{lines[li]['id']}-{si}.t.wav", pause, s, k))

report, durs = {}, {}
for li, l in enumerate(lines):
    cl = sent[li]; n = len(cl); i = l["id"]
    flt = "".join(f"[{j}]apad=pad_dur={c[1]}[a{j}];" for j, c in enumerate(cl)) + "".join(f"[a{j}]" for j in range(n))
    inp = [x for c in cl for x in ("-i", str(c[0]))]
    pre, mid, fin = tmp / f"{i}.pre.wav", tmp / f"{i}.mid.wav", out / f"{i}.wav"
    ff(*inp, "-filter_complex", f"{flt}concat=n={n}:v=0:a=1,highpass=f=70,acompressor=threshold=0.1:ratio=2:attack=10:release=200", "-ar", "24000", "-ac", "1", str(pre))
    m = subprocess.run(["ffmpeg", "-nostats", "-i", str(pre), "-af", "loudnorm=I=-18:TP=-2:LRA=11:print_format=json", "-f", "null", "-"], capture_output=True, text=True).stderr
    j = json.loads(m[m.rindex("{"):m.rindex("}") + 1])
    ln = f"loudnorm=I=-18:TP=-2:LRA=11:measured_I={j['input_i']}:measured_TP={j['input_tp']}:measured_LRA={j['input_lra']}:measured_thresh={j['input_thresh']}:offset={j['target_offset']}:linear=true"
    ff("-i", str(pre), "-af", f"{ln},alimiter=limit=0.89:level=disabled", "-ar", "24000", "-ac", "1", str(mid))
    d = sf.info(mid).duration
    ff("-i", str(mid), "-af", f"afade=t=in:d=0.03,afade=t=out:st={d - 0.03:.3f}:d=0.03", "-ar", "24000", "-ac", "1", str(fin))
    d = sf.info(fin).duration; durs[i] = round(d, 3)
    report[i] = dict(dur=round(d, 2), wps=round(len(l["text"].split()) / d, 2), lufs=round(lufs(fin), 1), sim=round(min(c[2] for c in cl), 2), rerolls=sum(c[3] for c in cl))
(out / "durations.json").write_text(json.dumps(durs, indent=1)); (out / "report.json").write_text(json.dumps(report, indent=1))
print(f"{'line':12} {'dur s':>6} {'w/s':>5} {'LUFS':>6} {'sim':>5} rerolls")
for i, r in report.items(): print(f"{i:12} {r['dur']:6} {r['wps']:5} {r['lufs']:6} {r['sim']:5} {r['rerolls']}")
low = [i for i, r in report.items() if r["sim"] < ASR_MIN]
if low: print(f"WARNING: below ASR threshold {ASR_MIN} after {REROLLS} re-rolls: {', '.join(low)}", file=sys.stderr)
import shutil; shutil.rmtree(tmp)
