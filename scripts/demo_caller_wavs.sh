#!/bin/sh
# Makes the test caller's WAVs (16 kHz mono, Kokoro voice am_echo) into OUT_DIR, with no podman exec:
# each line is one throwaway `podman run --rm` container on the stack's offline network that asks the tts service and exits.
# The customer ID line is spoken from the seeded callers file; the text goes in over stdin, so it is in no argument list and never printed.
# The live stack runs tts over mTLS: PKI_DIR names a client cert folder (ca.crt, tls.crt, tls.key; read-only mount), for example <main repo>/.pki/live/agent-client.
# Leave PKI_DIR empty and set TTS_URL=http://... for a plain-http tts.
# DEMO_SET=generic makes only enrol-1..3 for scripts/demo_voice_enrol.sh (three plain lines, no persona and no callers file); scripts/seed wavs uses it.
# The default set writes id.wav (the persona's ID) and enrol-1..3.wav for scripts/demo_voice_enrol.sh enrol and check (synthetic voice only).
# Run it again with VOICE=am_adam into another OUT_DIR for a stranger to reject.
set -eu
OUT="${1:?usage: $0 OUT_DIR}"
REPO="$(cd "$(dirname "$0")/.." && pwd)"
SET="${DEMO_SET:-voice}"
CALLERS="${DEMO_CALLERS:-$REPO/.secrets/demo/seed-callers.env}"; PERSONA="${DEMO_PERSONA:-Ana Demo}"
PKI="${PKI_DIR:-}"; URL="${TTS_URL:-$([ -n "$PKI" ] && echo https || echo http)://tts:8712/v1}"; NET="${TTS_NET:-${COMPOSE_PROJECT:-synapse}_offline}"; IMAGE="${APP_IMAGE:-localhost/synapse-app:latest}"; VOICE="${VOICE:-am_echo}"
[ "$SET" = generic ] || [ -r "$CALLERS" ] || { echo "no callers file at $CALLERS (set DEMO_CALLERS)" >&2; exit 1; }
case "$SET" in generic) NEEDID=;; *) NEEDID=1;; esac
[ -z "$NEEDID" ] || ID="$(awk -F'\t' -v p="$PERSONA" '$1=="customer-id" && $2==p {print $3; exit}' "$CALLERS")"
[ -z "$NEEDID" ] || [ -n "$ID" ] || { echo "persona \"$PERSONA\" has no customer-id in the callers file" >&2; exit 1; }
mkdir -p "$OUT"
PY='import sys,json,ssl,urllib.request as u
x=ssl.create_default_context(cafile="/tls/ca.crt") if sys.argv[1].startswith("https") else None
if x: x.load_cert_chain("/tls/tls.crt","/tls/tls.key")
b=json.dumps({"model":"kokoro","input":sys.stdin.read(),"voice":sys.argv[2],"response_format":"wav"}).encode()
sys.stdout.buffer.write(u.urlopen(u.Request(sys.argv[1]+"/audio/speech",b,{"content-type":"application/json"}),timeout=240,context=x).read())'
speak() { # name, text on stdin
  podman run --rm -i --timeout 300 ${PKI:+-v "$PKI:/tls:ro"} --network "$NET" --read-only --tmpfs /tmp --user app --cap-drop all --security-opt no-new-privileges \
    --entrypoint python "$IMAGE" -c "$PY" "$URL" "$VOICE" > "$OUT/$1.raw"
  ffmpeg -y -loglevel error -i "$OUT/$1.raw" -ar 16000 -ac 1 "$OUT/$1.wav" && rm "$OUT/$1.raw"
  echo "wrote $1.wav"
}
if [ "$SET" = generic ]; then # three distinct lines, each over 3 s of speech after trim (verify.py ENROL_MIN_SECONDS)
  printf '%s' "I have banked here for many years, mostly with my debit card and my savings account." | speak enrol-1
  printf '%s' "This morning I went to the market and I think I left my wallet at the bakery counter." | speak enrol-2
  printf '%s' "I would like to keep my account safe, so please help me sort this out today." | speak enrol-3
  exit 0
fi
printf '%s' "$ID" | sed 's/./&, /g; s/, $//' | speak id # "C, 2, 0, 0, 1": spoken one character at a time; holds the caller ID, keep it under results/ (git-ignored)
# voice enrolment clips for scripts/demo_voice_enrol.sh: three distinct lines, each over 3 s of speech after trim (verify.py ENROL_MIN_SECONDS)
printf '%s' "My name is Ana and I have banked here for many years, mostly with my debit card." | speak enrol-1
printf '%s' "This morning I went to the market and I think I left my wallet at the bakery counter." | speak enrol-2
printf '%s' "I would like to keep my account safe, so please help me sort this out today." | speak enrol-3
