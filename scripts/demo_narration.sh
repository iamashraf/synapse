#!/bin/sh
# Makes the narrator's WAV clips for one demo plus durations.json, with the settings in demos/narration.lock.json (the single source: engine, voice,
# speed, polish, loudness). No NARRATOR_* override is accepted and there is no other engine or voice to fall back to.
# Each line is one or more throwaway `podman run --rm` containers on the stack's offline network that ask the tts service and exit (same as demo_caller_wavs.sh).
# Lines come from demos/<demo-id>/narration.json ([{ id, text }]); clips go to $DEMO_OUT/<demo-id>/narration/<id>.wav (DEMO_OUT default results/demo-out, gitignored).
# The text goes in over stdin, so it is in no argument list. The live stack runs tts over mTLS: PKI_DIR names a client cert folder (ca.crt, tls.crt, tls.key).
# Leave PKI_DIR empty and set TTS_URL=http://... for a plain-http tts.
# Delivery: each line is split into sentences (. ? !), each sentence is spoken on its own, and the clips are joined with the lock's pauses.
# Then the lock's polish (EQ, no compressor), two-pass loudness per clip (measure, exact linear gain, 4x oversampled limiter at the true-peak ceiling),
# 30 ms fades. Each clip is checked against the lock's loudness, and by the local whisper (ASR gate) when its venv exists. See demos/narration-voice.md.
# Usage: scripts/demo_narration.sh <demo-id>      env: PKI_DIR, TTS_URL, TTS_NET, APP_IMAGE, DEMO_OUT, TTS_LAB (whisper venv: $TTS_LAB/orpheus-venv)
#        scripts/demo_narration.sh --sample       one short clip with the locked voice into $DEMO_OUT/narrator-sample/
set -eu
over=$(env | sed -n 's/^\(NARRATOR_[A-Za-z0-9_]*\)=.*/\1/p' | tr '\n' ' ')
[ -z "$over" ] || { echo "refusing: $over set; the narrator is locked in demos/narration.lock.json (edit the lock, not the env)" >&2; exit 2; }
ARG="${1:?usage: $0 <demo-id> | --sample}"
REPO="$(cd "$(dirname "$0")/.." && pwd)"
LOCK="$REPO/demos/narration.lock.json"
OUTROOT="${DEMO_OUT:-$REPO/results/demo-out}"
PKI="${PKI_DIR:-}"; URL="${TTS_URL:-$([ -n "$PKI" ] && echo https || echo http)://tts:8712/v1}"; NET="${TTS_NET:-synapse_offline}"; IMAGE="${APP_IMAGE:-localhost/synapse-app:latest}"
L() { node -e 'const l=JSON.parse(require("fs").readFileSync(process.argv[1],"utf8"));const v=process.argv[2].split(".").reduce((o,k)=>o[k],l);console.log(Array.isArray(v)?v.join(","):v)' "$LOCK" "$1"; }
[ "$(L engine)" = kokoro ] || { echo "lock engine $(L engine): only kokoro (the tts service) is supported" >&2; exit 2; }
VOICE=$(L voice); SPEED=$(L speed); POLISH=$(L polish); I=$(L loudness.I); TP=$(L loudness.TP); RATE=$(L clip.rate); FADE=$(L clip.fade_s)
LSHA=$(node -e 'console.log(require("crypto").createHash("sha256").update(require("fs").readFileSync(process.argv[1])).digest("hex"))' "$LOCK")
# the pins must match what the tts image is built from (deploy/manifest.toml, deploy/tts/requirements.lock)
for k in model voices; do
  grep -q "^sha256 = \"$(L tts.$k.sha256)\"" "$REPO/deploy/manifest.toml" || { echo "lock tts.$k.sha256 is not in deploy/manifest.toml: update the lock" >&2; exit 2; }
done
grep -q "^kokoro-onnx==$(L tts.kokoro_onnx) " "$REPO/deploy/tts/requirements.lock" || { echo "lock tts.kokoro_onnx $(L tts.kokoro_onnx) is not what deploy/tts/requirements.lock pins" >&2; exit 2; }
PY='import sys,json,ssl,urllib.request as u
x=ssl.create_default_context(cafile="/tls/ca.crt") if sys.argv[1].startswith("https") else None
if x: x.load_cert_chain("/tls/tls.crt","/tls/tls.key")
b=json.dumps({"model":"kokoro","input":sys.stdin.read(),"voice":sys.argv[2],"speed":float(sys.argv[3]),"response_format":"wav"}).encode()
sys.stdout.buffer.write(u.urlopen(u.Request(sys.argv[1]+"/audio/speech",b,{"content-type":"application/json","X-Synapse-Priority":"warm"}),timeout=60,context=x).read())'
speak() { # out dir, name, text on stdin
  podman run --rm -i ${PKI:+-v "$PKI:/tls:ro"} --network "$NET" --read-only --tmpfs /tmp --user app --cap-drop all --security-opt no-new-privileges \
    --entrypoint python "$IMAGE" -c "$PY" "$URL" "$VOICE" "$SPEED" > "$1/$2.raw"
  ffmpeg -y -loglevel error -i "$1/$2.raw" -ar "$RATE" -ac 1 "$1/$2.wav"
  rm "$1/$2.raw"
}
# integrated loudness and true peak of a file: "I TP" (I is -70.0 when the clip is too short or quiet to measure)
measure() { ffmpeg -nostats -i "$1" -af ebur128=peak=true -f null - 2>&1 | awk '/Summary/{s=1} s&&/ I:/{i=$2} s&&/Peak:/{p=$2} END{print i, p}'; }
LIM=$(awk -v t="$TP" 'BEGIN{printf "%.4f", 10 ^ ((t - 0.7) / 20)}') # 0.7 dB under the ceiling: the 4x limiter overshoots after downsampling (seen up to +0.6 dB)
level() { # in, out, gain dB: exact linear gain, then a 4x oversampled limiter at the true-peak ceiling
  ffmpeg -y -loglevel error -i "$1" -af "volume=${3}dB,aresample=$((RATE * 4)),alimiter=limit=$LIM:level=disabled:attack=8:release=100,aresample=$RATE" -ar "$RATE" -ac 1 "$2"
}
fades() { d=$(ffprobe -v error -show_entries format=duration -of csv=p=0 "$1"); ffmpeg -y -loglevel error -i "$1" -af "afade=t=in:d=$FADE,afade=t=out:st=$(awk -v d="$d" -v f="$FADE" 'BEGIN{printf "%.3f", d - f}'):d=$FADE" -ar "$RATE" -ac 1 "$2"; }
ok_id() { case "$1" in ''|-*|*[!abcdefghijklmnopqrstuvwxyz0123456789-]*) return 1;; esac; } # same rule as parseLines in e2e/demo/narrate.mjs: ^[a-z0-9][a-z0-9-]*$
if [ "$ARG" = --sample ]; then
  D="$OUTROOT/narrator-sample"; mkdir -p "$D"
  printf '%s' "This is the Synapse console. I will show you each step, and explain what it does." | speak "$D" "$VOICE.pre"
  ffmpeg -y -loglevel error -i "$D/$VOICE.pre.wav" -af "$POLISH" "$D/$VOICE.eq.wav"
  set -- $(measure "$D/$VOICE.eq.wav"); level "$D/$VOICE.eq.wav" "$D/$VOICE.lv.wav" "$(awk -v t="$I" -v m="$1" 'BEGIN{print t - m}')"; fades "$D/$VOICE.lv.wav" "$D/$VOICE.wav"
  rm "$D/$VOICE".*.wav; echo "wrote $D/$VOICE.wav ($(measure "$D/$VOICE.wav") LUFS/dBTP)"
  exit 0
fi
ok_id "$ARG" || { echo "bad demo id \"$ARG\": lowercase letters, digits and - only" >&2; exit 1; }
SRC="$REPO/demos/$ARG/narration.json"
[ -r "$SRC" ] || { echo "no narration file at $SRC" >&2; exit 1; }
D="$OUTROOT/$ARG/narration"; mkdir -p "$D"; rm -f "$D"/*.wav "$D/durations.json"
# one TSV row per sentence: id, pause after it (s), text
node -e 'const [src, stop, q] = process.argv.slice(1); for (const l of JSON.parse(require("fs").readFileSync(src, "utf8"))) {
  const ss = l.text.replace(/\s+/g, " ").trim().match(/[^.?!]+[.?!]*/g).map((x) => x.trim()).filter(Boolean);
  ss.forEach((t, i) => console.log(l.id + "\t" + (i === ss.length - 1 ? 0 : /\?$/.test(t) ? q : stop) + "\t" + t)); }' "$SRC" "$(L clip.pause_stop_s)" "$(L clip.pause_question_s)" > "$D/.rows"
T="$D/.tmp"; rm -rf "$T"; mkdir -p "$T"
prev=""; n=0; ins=""; flt=""
join() { # join the sentences of $prev and apply the polish: $T/$prev.eq.wav
  [ -n "$prev" ] || return 0
  ffmpeg -y -loglevel error $ins -filter_complex "${flt}$(i=0; while [ $i -lt $n ]; do printf '[a%s]' $i; i=$((i+1)); done)concat=n=$n:v=0:a=1,$POLISH" -ar "$RATE" -ac 1 "$T/$prev.eq.wav"
  echo "$prev" >> "$T/.ids"
}
while IFS="$(printf '\t')" read -r id pause text; do
  ok_id "$id" || { echo "bad line id \"$id\"" >&2; exit 1; }
  if [ "$id" != "$prev" ]; then join; prev="$id"; n=0; ins=""; flt=""; fi
  printf '%s' "$text" | speak "$T" "$id-$n"
  ins="$ins -i $T/$id-$n.wav"; flt="${flt}[$n]apad=pad_dur=$pause[a$n];"; n=$((n + 1))
done < "$D/.rows"
join
[ -s "$T/.ids" ] || { echo "no clips were made" >&2; exit 1; }
# pass 1: measure each line; a line too short to measure (I = -70) takes the median gain of the others
while read -r id; do echo "$id $(measure "$T/$id.eq.wav")"; done < "$T/.ids" > "$T/.m1"
MED=$(awk -v t="$I" '$2 > -70 {print t - $2}' "$T/.m1" | sort -n | awk '{a[NR]=$1} END{print NR ? a[int((NR+1)/2)] : 0}')
bad=""
while read -r id mi mtp; do
  g=$(awk -v t="$I" -v m="$mi" -v f="$MED" 'BEGIN{print (m > -70 ? t - m : f)}')
  level "$T/$id.eq.wav" "$T/$id.lv.wav" "$g"
  # the limiter takes a little off the loudness: up to three correction passes with the residual (a peaky line needs more than one)
  for _ in 1 2 3; do
    set -- $(measure "$T/$id.lv.wav")
    [ "${1%.*}" -gt -70 ] && awk -v t="$I" -v m="$1" 'BEGIN{exit !(t - m > 0.2 || m - t > 0.2)}' || break
    g=$(awk -v g="$g" -v t="$I" -v m="$1" 'BEGIN{print g + t - m}'); level "$T/$id.eq.wav" "$T/$id.lv.wav" "$g"
  done
  fades "$T/$id.lv.wav" "$D/$id.wav"
  set -- $(measure "$D/$id.wav"); dur=$(ffprobe -v error -show_entries format=duration -of csv=p=0 "$D/$id.wav")
  echo "wrote $D/$id.wav  ${dur}s  I $1 LUFS  TP $2 dBTP  gain ${g} dB"
  # a clip over 1 s must land within 0.5 LU of the target and under the ceiling (+0.2 dB for the measurement)
  awk -v i="$1" -v p="$2" -v d="$dur" -v t="$I" -v c="$TP" 'BEGIN{exit !((d < 1 || (i - t <= 0.5 && t - i <= 0.5)) && p <= c + 0.2)}' || bad="$bad $id"
done < "$T/.m1"
[ -z "$bad" ] || { echo "loudness out of the lock's range:$bad" >&2; exit 1; }
# ASR gate: whisper on each final clip, letters-only similarity to the line text
WPY="${TTS_LAB:-$HOME/synapse-run/tts-lab}/orpheus-venv/bin/python"
if [ -x "$WPY" ]; then
  rc=0; HF_HUB_OFFLINE=1 "$WPY" "$REPO/scripts/narration_asr.py" "$SRC" "$D" "$(L asr.model)" "$(L asr.min)" > "$D/asr.txt" || rc=$?
  cat "$D/asr.txt"
  [ "$rc" -eq 0 ] || { echo "ASR gate failed (min $(L asr.min)): reword the line, see $D/asr.txt" >&2; exit 1; }
else
  echo "WARNING: ASR gate SKIPPED: no whisper venv at $WPY (scripts/tts_orpheus/setup.sh makes it)" >&2
fi
rm -rf "$T" "$D/.rows"
# durations.json: { "<id>": seconds, "_lock": sha256 of the lock }, read by e2e/demo/narrate.mjs and scripts/demo_narrated_mux.mjs (both refuse another lock)
for f in "$D"/*.wav; do printf '%s\t%s\n' "$(basename "$f" .wav)" "$(ffprobe -v error -show_entries format=duration -of csv=p=0 "$f")"; done |
  node -e 'const o={};for(const l of require("fs").readFileSync(0,"utf8").trim().split("\n")){const[k,v]=l.split("\t");o[k]=Math.round(v*1000)/1000}o._lock=process.argv[2];require("fs").writeFileSync(process.argv[1],JSON.stringify(o,null,1))' "$D/durations.json" "$LSHA"
echo "wrote $D/durations.json (lock ${LSHA%"${LSHA#????????????}"})"
