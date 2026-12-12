#!/bin/sh
# Makes the caller's WAVs for demo 2 (16 kHz mono, Kokoro voice am_echo) into OUT_DIR, with no podman exec:
# each line is one throwaway `podman run --rm` container on the stack's offline network that asks the tts service and exits.
# The customer ID line is spoken from the seeded callers file; the text goes in over stdin, so it is in no argument list and never printed.
# The live stack runs tts over mTLS: PKI_DIR names a client cert folder (ca.crt, tls.crt, tls.key; read-only mount), for example <main repo>/.pki/live/agent-client.
# Leave PKI_DIR empty and set TTS_URL=http://... for a plain-http tts.
# DEMO_SET=turns makes the turn-detection lines (pause-a, pause-b, long, cut, two, topic); it needs no persona. Point DEMO_WAVS at the OUT_DIR.
# DEMO_SET=goodbye makes the three lines of goodbye-and-hang-up (hours, bye, feedback); it needs no persona.
# DEMO_SET=upset makes three escalating caller lines (upset-fee, upset-fed-up, upset-why); it needs no persona. Point DEMO_WAVS at the OUT_DIR.
# DEMO_SET=voice-request makes request.wav, the spoken Builder chat request of build-by-voice, from the env DEMO_SAY (letters only in the flow name); it needs no persona.
# DEMO_SET=branch-hours makes the one line of build-an-agent-and-explain-its-call (airport); it needs no persona.
# DEMO_SET=the-call makes the three lines of the-call (rate, hours, person); it needs no persona.
# DEMO_SET=generic makes only enrol-1..3 for scripts/demo_voice_enrol.sh (three plain lines, no persona and no callers file); scripts/seed wavs uses it.
# DEMO_SET=orders makes the four lines of the order-refund call (two order numbers, refund, yes); default voice am_echo, it needs no persona.
# The lost-card set also writes enrol-1..3.wav for scripts/demo_voice_enrol.sh (synthetic voice only). Run it again with VOICE=am_adam into another OUT_DIR for a stranger to reject.
# Usage: scripts/demo_caller_wavs.sh OUT_DIR     env: PKI_DIR, DEMO_CALLERS (seed file), DEMO_PERSONA (default Ana Demo), TTS_URL, TTS_NET, APP_IMAGE, VOICE
set -eu
OUT="${1:?usage: $0 OUT_DIR}"
REPO="$(cd "$(dirname "$0")/.." && pwd)"
SET="${DEMO_SET:-lost-card}"
CALLERS="${DEMO_CALLERS:-$REPO/.secrets/demo/seed-callers.env}"; PERSONA="${DEMO_PERSONA:-Ana Demo}"
PKI="${PKI_DIR:-}"; URL="${TTS_URL:-$([ -n "$PKI" ] && echo https || echo http)://tts:8712/v1}"; NET="${TTS_NET:-${COMPOSE_PROJECT:-synapse}_offline}"; IMAGE="${APP_IMAGE:-localhost/synapse-app:latest}"; VOICE="${VOICE:-am_echo}"
[ "$SET" = generic ] || [ -r "$CALLERS" ] || { echo "no callers file at $CALLERS (set DEMO_CALLERS)" >&2; exit 1; }
case "$SET" in upset|turns|goodbye|branch-hours|voice-request|generic) NEEDID=;; *) NEEDID=1;; esac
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
if [ "$SET" = voice-request ]; then # the request of build-by-voice.spec.mjs
  printf '%s' "${DEMO_SAY:?set DEMO_SAY}" | speak request
  exit 0
fi
if [ "$SET" = branch-hours ]; then # the line of build-an-agent-and-explain-its-call.spec.mjs
  printf '%s' "When does the airport branch open?" | speak airport
  exit 0
fi
if [ "$SET" = the-call ]; then # the lines of the-call.spec.mjs
  printf '%s' "What is the euro rate in US dollars?" | speak rate
  printf '%s' "Thanks. When does the airport branch open?" | speak hours
  printf '%s' "Can I speak to a person, please?" | speak person
  exit 0
fi
if [ "$SET" = orders ]; then # the order-refund call
  printf '%s' "order four eight two one" | speak order-a
  printf '%s' "order four eight two two" | speak order-b
  printf '%s' "refund it please" | speak refund
  printf '%s' "yes" | speak yes
  exit 0
fi
if [ "$SET" = goodbye ]; then # the lines of goodbye-and-hang-up.spec.mjs
  printf '%s' "What time does a branch open on Saturday?" | speak hours
  printf '%s' "Thank you, goodbye." | speak bye
  printf '%s' "It was quick and really helpful." | speak feedback
  exit 0
fi
if [ "$SET" = turns ]; then # turn detection: pause-a and pause-b are one sentence, played 0.6 s apart
  printf '%s' "Hi, I would like to ask about" | speak pause-a
  printf '%s' "your branch opening hours." | speak pause-b
  printf '%s' "Please explain in detail how your personal loans work." | speak long
  printf '%s' "Sorry, stop there. I have another question." | speak cut
  printf '%s' "What are your weekend hours, and what is the current loan rate?" | speak two
  printf '%s' "Actually, I have lost my debit card." | speak topic
  exit 0
fi
if [ "$SET" = upset ]; then # these lines escalate on purpose (the observer needs angry, distressed or a worsening frustrated)
  printf '%s' "I've been charged a fee again, and nobody has explained why." | speak upset-fee
  printf '%s' "This is the third time I've called. I'm really fed up." | speak upset-fed-up
  printf '%s' "Just tell me why you took my money." | speak upset-why
  exit 0
fi
# the lines of 02-call.spec.mjs (LINES), by file name
printf '%s' "Hi, I lost my debit card." | speak lost
printf '%s' "Done." | speak done
printf '%s' "Please freeze my debit card." | speak freeze
printf '%s' "Yes, freeze it." | speak yes-freeze
printf '%s' "Please order a replacement." | speak replace
printf '%s' "Yes." | speak yes
printf '%s' "Thanks, that is all." | speak bye
printf '%s' "What is my balance, please?" | speak balance # the keypad call's ask (DEMO_ASK_WAV)
printf '%s' "C, 9, 9, 9, 9" | speak wrong-id # j2: a made-up ID that never matches (voice ID is tried three times before the keypad)
printf '%s' "$ID" | sed 's/./&, /g; s/, $//' | speak id # "C, 2, 0, 0, 1": spoken one character at a time; holds the demo ID, mute it in the published audio (scripts/demo_mux.sh ranges)
# voice enrolment clips for scripts/demo_voice_enrol.sh: three distinct lines, each over 3 s of speech after trim (verify.py ENROL_MIN_SECONDS)
printf '%s' "My name is Ana and I have banked here for many years, mostly with my debit card." | speak enrol-1
printf '%s' "This morning I went to the market and I think I left my wallet at the bakery counter." | speak enrol-2
printf '%s' "I would like to keep my account safe, so please help me sort this out today." | speak enrol-3
