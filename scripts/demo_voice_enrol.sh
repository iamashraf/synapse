#!/bin/sh
# Enrols the demo persona Ana Demo (C2001) by voice, offline, for the demo stack only. Synthetic voice only: never enrol a real person.
# enrol: makes a fresh key and the sealed template store in .secrets/demo/voiceprint/ (dir 0700, files 0600, git-ignored), from
#   enrol-1..3.wav of scripts/demo_caller_wavs.sh, in one throwaway container with no network. Refuses if either file exists:
#   a new key would orphan a store call-state has loaded. To start over, move the folder aside first.
# check: scores C2001 with id.wav (must match) and a stranger's id.wav (VOICE=am_adam, must not), plain and after an Opus round trip,
#   reading the store exactly as call-state does (read-only mount, VoicePrints.load). Prints pass/fail and margins, never a key or vector.
# Usage: scripts/demo_voice_enrol.sh enrol WAV_DIR | check WAV_DIR STRANGER_WAV_DIR     env: APP_IMAGE, SECRETS_DIR
set -eu
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
IMG="${APP_IMAGE:-localhost/synapse-app:latest}"
VP="${SECRETS_DIR:-$ROOT/.secrets/demo}/voiceprint"
MODEL="$ROOT/models/wespeaker-resnet34-lm.onnx"
CID=C2001  # Ana Demo, the j2 persona; the only customer this enrols
MODE="${1:-}"; WAV="${2:?usage: $0 enrol WAV_DIR | check WAV_DIR STRANGER_WAV_DIR}"
[ -r "$MODEL" ] || { echo "no model at $MODEL" >&2; exit 1; }
run() { podman run --rm --timeout 300 --network none --read-only --tmpfs /tmp --user app --cap-drop all --security-opt no-new-privileges \
  -e VOICEPRINT_MODEL=/app/models/wespeaker-resnet34-lm.onnx -v "$MODEL:/app/models/wespeaker-resnet34-lm.onnx:ro" \
  -v "$(cd "$WAV" && pwd):/wav:ro" "$@"; }
LOAD='import sys,wave,numpy as np
from synapse.voiceprint.embedder import Embedder
from synapse.voiceprint.features import trim_silence
def pcm(p):
    with wave.open(p) as w:
        assert w.getframerate()==16000 and w.getnchannels()==1 and w.getsampwidth()==2, p
        return np.frombuffer(w.readframes(w.getnframes()),np.int16).astype(np.float32)/32768
E=Embedder()
'
case "$MODE" in
enrol)
  for f in "$VP/key" "$VP/voiceprints.sealed"; do [ ! -e "$f" ] || { echo "$f exists; refusing (move the folder aside to start over)" >&2; exit 1; }; done
  for f in key voiceprints.sealed; do git -C "$ROOT" check-ignore -q "$VP/$f" || { echo "$VP/$f is not git-ignored; refusing" >&2; exit 1; }; done
  umask 077; mkdir -p "$VP"; chmod 700 "$VP"
  k="$(openssl rand -hex 32)" || k=""
  [ "${#k}" -eq 64 ] || { echo "could not generate the key (openssl failed)" >&2; exit 1; }
  printf '%s\n' "$k" > "$VP/key.tmp" && mv "$VP/key.tmp" "$VP/key"; k=""
  run -v "$VP:/vp" "$IMG" python -c "$LOAD
from synapse.callstate.voiceprints import VoicePrints, read_key_file
from synapse.workers.verify import ENROL_CLIPS, ENROL_MIN_SECONDS
vecs=[]
for i in range(1,ENROL_CLIPS+1):
    x=pcm(f'/wav/enrol-{i}.wav')
    assert len(trim_silence(x))>=ENROL_MIN_SECONDS*16000, f'enrol-{i}.wav is under {ENROL_MIN_SECONDS} s after trim'
    v=E.embed_utterance(x,16000); assert v is not None, f'enrol-{i}.wav gave no embedding'; vecs.append(v)
VoicePrints(path='/vp/voiceprints.sealed',key=read_key_file('/vp/key')).enrol(sys.argv[1],vecs)
print(f'enrolled {sys.argv[1]} from {len(vecs)} clips')" "$CID" || { rm -f "$VP/key" "$VP/voiceprints.sealed"; exit 1; }  # no store without its key, no key without a store: a rerun starts clean
  chmod 600 "$VP/key" "$VP/voiceprints.sealed"
  ;;
check)
  S="$(cd "${3:?usage: $0 check WAV_DIR STRANGER_WAV_DIR}" && pwd)"
  run -v "$VP:/run/demo/voiceprint:ro" -v "$S:/stranger:ro" "$IMG" python -c "$LOAD
from pathlib import Path
from synapse.callstate.voiceprints import VoicePrints, DEFAULT_THRESHOLD as T
from synapse.voiceprint.audio import opus_roundtrip
vp=VoicePrints.load(Path('/run/demo/voiceprint/voiceprints.sealed'),'/run/demo/voiceprint/key')
cid=sys.argv[1]; ok=True
for name,p,want in (('same voice','/wav/id.wav',True),('stranger','/stranger/id.wav',False)):
    for opus in (False,True):
        x=pcm(p); x=opus_roundtrip(x) if opus else x
        v=E.embed_utterance(x,16000); assert v is not None, f'{p} gave no embedding (under 1.5 s after trim)'
        s=vp.score(cid,v); good=(s>=T)==want; ok&=good
        print(f\"{'pass' if good else 'FAIL'} {name}{' (opus)' if opus else ''}: margin {s-T:+.3f}\")
sys.exit(0 if ok else 1)" "$CID"
  ;;
*) echo "usage: $0 enrol WAV_DIR | check WAV_DIR STRANGER_WAV_DIR" >&2; exit 64 ;;
esac
