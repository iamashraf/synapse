#!/bin/sh
# Makes the narrator's WAV clips for one demo (24 kHz mono, Kokoro) plus durations.json, with no podman exec:
# each line is one throwaway `podman run --rm` container on the stack's offline network that asks the tts service and exits (same as demo_caller_wavs.sh).
# Lines come from docs/demo/<demo-id>/narration.json ([{ id, text }]); clips go to $DEMO_OUT/<demo-id>/narration/<id>.wav (DEMO_OUT default results/demo-out, gitignored).
# The text goes in over stdin, so it is in no argument list. The live stack runs tts over mTLS: PKI_DIR names a client cert folder (ca.crt, tls.crt, tls.key).
# Leave PKI_DIR empty and set TTS_URL=http://... for a plain-http tts.
# Usage: scripts/demo_narration.sh <demo-id>      env: NARRATOR_VOICE (default: alternates by demo number), PKI_DIR, TTS_URL, TTS_NET, APP_IMAGE, DEMO_OUT
#        scripts/demo_narration.sh --sample       one short clip each for af_nicole, bf_emma, am_eric into $DEMO_OUT/narrator-sample/, to pick a voice
set -eu
ARG="${1:?usage: $0 <demo-id> | --sample}"
REPO="$(cd "$(dirname "$0")/.." && pwd)"
OUTROOT="${DEMO_OUT:-$REPO/results/demo-out}"
PKI="${PKI_DIR:-}"; URL="${TTS_URL:-$([ -n "$PKI" ] && echo https || echo http)://tts:8712/v1}"; NET="${TTS_NET:-synapse_offline}"; IMAGE="${APP_IMAGE:-localhost/synapse-app:latest}"
PY='import sys,json,ssl,urllib.request as u
x=ssl.create_default_context(cafile="/tls/ca.crt") if sys.argv[1].startswith("https") else None
if x: x.load_cert_chain("/tls/tls.crt","/tls/tls.key")
b=json.dumps({"model":"kokoro","input":sys.stdin.read(),"voice":sys.argv[2],"response_format":"wav"}).encode()
sys.stdout.buffer.write(u.urlopen(u.Request(sys.argv[1]+"/audio/speech",b,{"content-type":"application/json"}),timeout=60,context=x).read())'
speak() { # out dir, name, voice, text on stdin
  podman run --rm -i ${PKI:+-v "$PKI:/tls:ro"} --network "$NET" --read-only --tmpfs /tmp --user app --cap-drop all --security-opt no-new-privileges \
    --entrypoint python "$IMAGE" -c "$PY" "$URL" "$3" > "$1/$2.raw"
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
SRC="$REPO/docs/demo/$ARG/narration.json"
[ -r "$SRC" ] || { echo "no narration file at $SRC" >&2; exit 1; }
D="$OUTROOT/$ARG/narration"; mkdir -p "$D"
# the voice alternates between demos by the demo's leading number (04 nicole, 05 emma, 06 eric, 07 nicole ...); NARRATOR_VOICE overrides
N=$(printf '%s' "$ARG" | sed -n 's/^\([0-9][0-9]*\).*/\1/p'); N=$((10#${N:-4}))
set -- af_nicole bf_emma am_eric; shift $(((N + 2) % 3)); VOICE="${NARRATOR_VOICE:-$1}"
node -e 'for (const l of JSON.parse(require("fs").readFileSync(process.argv[1], "utf8"))) console.log(l.id + "\t" + l.text.replace(/\s+/g, " "))' "$SRC" |
while IFS="$(printf '\t')" read -r id text; do
  ok_id "$id" || { echo "bad line id \"$id\"" >&2; exit 1; }
  printf '%s' "$text" | speak "$D" "$id" "$VOICE"
done
set -- "$D"/*.wav; [ -e "$1" ] || { echo "no wav clips were made in $D" >&2; exit 1; }
# durations.json: { "<id>": seconds }, read by e2e/demo/narrate.mjs and scripts/demo_narrated_mux.mjs
for f in "$D"/*.wav; do printf '%s\t%s\n' "$(basename "$f" .wav)" "$(ffprobe -v error -show_entries format=duration -of csv=p=0 "$f")"; done |
  node -e 'const o={};for(const l of require("fs").readFileSync(0,"utf8").trim().split("\n")){const[k,v]=l.split("\t");o[k]=Math.round(v*1000)/1000}require("fs").writeFileSync(process.argv[1],JSON.stringify(o,null,1))' "$D/durations.json"
echo "wrote $D/durations.json"
