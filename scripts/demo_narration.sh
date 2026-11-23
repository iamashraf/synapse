#!/bin/sh
# Makes the narrator's WAV clips for one demo (24 kHz mono, Kokoro) plus durations.json, with no podman exec:
# each line is one throwaway `podman run --rm` container on the stack's offline network that asks the tts service and exits (same as demo_caller_wavs.sh).
# Lines come from demos/<demo-id>/narration.json ([{ id, text }]); clips go to $DEMO_OUT/<demo-id>/narration/<id>.wav (DEMO_OUT default results/demo-out, gitignored).
# The text goes in over stdin, so it is in no argument list. The live stack runs tts over mTLS: PKI_DIR names a client cert folder (ca.crt, tls.crt, tls.key).
# Leave PKI_DIR empty and set TTS_URL=http://... for a plain-http tts.
# Delivery: each line is split into sentences (. ? !), each sentence is spoken on its own, and the clips are joined with a pause set by the closing mark
# (0.45 s after a full stop or !, 0.8 s after a question). Then highpass 70 Hz, light compression, loudnorm to -18 LUFS, 30 ms fades. See demos/narration-voice.md.
# Engine: NARRATOR_ENGINE=orpheus (default when scripts/tts_orpheus/setup.sh has been run; local, no podman) or kokoro (the tts service, below).
#   Orpheus needs no stack; if it is not set up or fails to start, this script says so and falls back to Kokoro. See scripts/tts_orpheus/ and demos/narration-voice.md.
# Usage: scripts/demo_narration.sh <demo-id>      env: NARRATOR_VOICE (default: alternates by demo number), NARRATOR_SPEED (default 0.95, tts accepts 0.5-2.0),
#        PKI_DIR, TTS_URL, TTS_NET, APP_IMAGE, DEMO_OUT. The tts service accepts only a single named voice (no a+b blends).
#        scripts/demo_narration.sh --sample       one short clip each for af_nicole, bf_emma, am_eric into $DEMO_OUT/narrator-sample/, to pick a voice
set -eu
ARG="${1:?usage: $0 <demo-id> | --sample}"
REPO="$(cd "$(dirname "$0")/.." && pwd)"
OUTROOT="${DEMO_OUT:-$REPO/results/demo-out}"
PKI="${PKI_DIR:-}"; URL="${TTS_URL:-$([ -n "$PKI" ] && echo https || echo http)://tts:8712/v1}"; NET="${TTS_NET:-synapse_offline}"; IMAGE="${APP_IMAGE:-localhost/synapse-app:latest}"
SPEED="${NARRATOR_SPEED:-0.95}"
PY='import sys,json,ssl,urllib.request as u
x=ssl.create_default_context(cafile="/tls/ca.crt") if sys.argv[1].startswith("https") else None
if x: x.load_cert_chain("/tls/tls.crt","/tls/tls.key")
b=json.dumps({"model":"kokoro","input":sys.stdin.read(),"voice":sys.argv[2],"speed":float(sys.argv[3]),"response_format":"wav"}).encode()
sys.stdout.buffer.write(u.urlopen(u.Request(sys.argv[1]+"/audio/speech",b,{"content-type":"application/json"}),timeout=60,context=x).read())'
speak() { # out dir, name, voice, text on stdin
  podman run --rm -i ${PKI:+-v "$PKI:/tls:ro"} --network "$NET" --read-only --tmpfs /tmp --user app --cap-drop all --security-opt no-new-privileges \
    --entrypoint python "$IMAGE" -c "$PY" "$URL" "$3" "$SPEED" > "$1/$2.raw"
  ffmpeg -y -loglevel error -i "$1/$2.raw" -ar 24000 -ac 1 "$1/$2.wav"
  rm "$1/$2.raw"
  echo "wrote $1/$2.wav"
}
ok_id() { case "$1" in ''|-*|*[!abcdefghijklmnopqrstuvwxyz0123456789-]*) return 1;; esac; } # same rule as parseLines in e2e/demo/narrate.mjs: ^[a-z0-9][a-z0-9-]*$
if [ "$ARG" = --sample ]; then
  D="$OUTROOT/narrator-sample"; mkdir -p "$D"
  for v in af_nicole bf_emma am_eric; do
    printf '%s' "This is the Synapse console. I will show you each step, and explain what it does." | speak "$D" "$v" "$v"
  done
  exit 0
fi
ok_id "$ARG" || { echo "bad demo id \"$ARG\": lowercase letters, digits and - only" >&2; exit 1; }
SRC="$REPO/demos/$ARG/narration.json"
[ -r "$SRC" ] || { echo "no narration file at $SRC" >&2; exit 1; }
D="$OUTROOT/$ARG/narration"; mkdir -p "$D"
ENGINE="${NARRATOR_ENGINE:-orpheus}"
if [ "$ENGINE" = orpheus ]; then
  rc=0; sh "$REPO/scripts/tts_orpheus/run.sh" "$ARG" "$D" || rc=$?
  [ "$rc" -eq 0 ] && exit 0
  # an explicit NARRATOR_ENGINE=orpheus must not silently turn into another voice
  [ -n "${NARRATOR_ENGINE:-}" ] && { echo "orpheus failed (exit $rc), not falling back because NARRATOR_ENGINE is set" >&2; exit "$rc"; }
  echo "orpheus unavailable (exit $rc, see above): falling back to Kokoro. Set NARRATOR_ENGINE=kokoro to silence this." >&2
fi
# the voice alternates between demos by the demo's leading number (04 nicole, 05 emma, 06 eric, 07 nicole ...); NARRATOR_VOICE overrides
N=$(printf '%s' "$ARG" | sed -n 's/^\([0-9][0-9]*\).*/\1/p'); N=$((10#${N:-4}))
set -- af_nicole bf_emma am_eric; shift $(((N + 2) % 3)); VOICE="${NARRATOR_VOICE:-$1}"
# one TSV row per sentence: id, pause after it (s), text
node -e 'for (const l of JSON.parse(require("fs").readFileSync(process.argv[1], "utf8"))) {
  const ss = l.text.replace(/\s+/g, " ").trim().match(/[^.?!]+[.?!]*/g).map((x) => x.trim()).filter(Boolean);
  ss.forEach((t, i) => console.log(l.id + "\t" + (i === ss.length - 1 ? 0 : /\?$/.test(t) ? 0.8 : 0.45) + "\t" + t)); }' "$SRC" > "$D/.rows"
T="$D/.tmp"; rm -rf "$T"; mkdir -p "$T"
prev=""; n=0; ins=""; flt=""
finish() { # join the sentences of $prev, polish, write $D/$prev.wav
  [ -n "$prev" ] || return 0
  ffmpeg -y -loglevel error $ins -filter_complex "${flt}$(i=0; while [ $i -lt $n ]; do printf '[a%s]' $i; i=$((i+1)); done)concat=n=$n:v=0:a=1,highpass=f=70,acompressor=threshold=0.1:ratio=2:attack=10:release=200,loudnorm=I=-18:TP=-2:LRA=11" -ar 24000 -ac 1 "$T/$prev.pre.wav"
  dur=$(ffprobe -v error -show_entries format=duration -of csv=p=0 "$T/$prev.pre.wav")
  ffmpeg -y -loglevel error -i "$T/$prev.pre.wav" -af "afade=t=in:d=0.03,afade=t=out:st=$(echo "$dur - 0.03" | bc -l):d=0.03" -ar 24000 -ac 1 "$D/$prev.wav"
  echo "wrote $D/$prev.wav"
}
while IFS="$(printf '\t')" read -r id pause text; do
  ok_id "$id" || { echo "bad line id \"$id\"" >&2; exit 1; }
  if [ "$id" != "$prev" ]; then finish; prev="$id"; n=0; ins=""; flt=""; fi
  printf '%s' "$text" | speak "$T" "$id-$n" "$VOICE" > /dev/null
  ins="$ins -i $T/$id-$n.wav"; flt="${flt}[$n]apad=pad_dur=$pause[a$n];"; n=$((n + 1))
done < "$D/.rows"
finish
rm -rf "$T" "$D/.rows"
set -- "$D"/*.wav; [ -e "$1" ] || { echo "no wav clips were made in $D" >&2; exit 1; }
# durations.json: { "<id>": seconds }, read by e2e/demo/narrate.mjs and scripts/demo_narrated_mux.mjs
for f in "$D"/*.wav; do printf '%s\t%s\n' "$(basename "$f" .wav)" "$(ffprobe -v error -show_entries format=duration -of csv=p=0 "$f")"; done |
  node -e 'const o={};for(const l of require("fs").readFileSync(0,"utf8").trim().split("\n")){const[k,v]=l.split("\t");o[k]=Math.round(v*1000)/1000}require("fs").writeFileSync(process.argv[1],JSON.stringify(o,null,1))' "$D/durations.json"
echo "wrote $D/durations.json"
