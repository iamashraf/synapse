#!/bin/sh
# Enrols the demo persona Ana Demo (C2001) by voice, offline, for the demo stack only. Synthetic voice only: never enrol a real person.
# The sealed template store lives in .secrets/demo/voiceprint/, its key in .secrets/demo/voiceprint-key/ (dirs 0700, files 0600, git-ignored);
# call-state mounts the store writable (an erasure rewrites it) and the key folder read-only. Every container here reads the key from a
# read-only mount; the key never travels as an argument or an environment value.
# enrol: makes a fresh key and the store, from enrol-1..3.wav of scripts/demo_caller_wavs.sh, in one throwaway container with no network.
#   Refuses if either file exists: a new key would orphan a store call-state has loaded. To start over, move both folders aside first.
# reenrol: puts C2001 back into the existing store after an erasure, with the existing key (never makes one). Refuses if the key, the store
#   or a WAV is missing. Prints "already enrolled" (nothing changed) or "re-enrolled" (the store was replaced atomically; recreate call-state).
# replace: as reenrol, but replaces C2001's template even when one is there (the demo caller's voice changed). Other entries are kept.
# check: scores C2001 with id.wav (must match) and a stranger's id.wav (VOICE=am_adam, must not), plain and after an Opus round trip,
#   reading the store exactly as call-state does (read-only mounts, VoicePrints.load). Prints pass/fail and margins, never a key or vector.
# Usage: scripts/demo_voice_enrol.sh enrol WAV_DIR | reenrol WAV_DIR | replace WAV_DIR | check WAV_DIR STRANGER_WAV_DIR     env: APP_IMAGE, DEMO_VOICE_DIR (or SECRETS_DIR), ENROL_CUSTOMER (default C2001)
set -eu
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
IMG="${APP_IMAGE:-localhost/synapse-app:latest}"
VP="${DEMO_VOICE_DIR:-${SECRETS_DIR:-$ROOT/.secrets/demo}}/voiceprint"
KD="${DEMO_VOICE_DIR:-${SECRETS_DIR:-$ROOT/.secrets/demo}}/voiceprint-key"
MODEL="$ROOT/models/wespeaker-resnet34-lm.onnx"
CID="${ENROL_CUSTOMER:-C2001}"  # C2001 is Ana Demo, the j2 persona; scripts/seed voice names its own caller. One customer per run
MODE="${1:-}"; WAV="${2:?usage: $0 enrol WAV_DIR | reenrol WAV_DIR | check WAV_DIR STRANGER_WAV_DIR}"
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
CLIPS='
from synapse.workers.verify import ENROL_CLIPS, ENROL_MIN_SECONDS
def clips():
    vecs=[]
    for i in range(1,ENROL_CLIPS+1):
        x=pcm(f"/wav/enrol-{i}.wav")
        assert len(trim_silence(x))>=ENROL_MIN_SECONDS*16000, f"enrol-{i}.wav is under {ENROL_MIN_SECONDS} s after trim"
        v=E.embed_utterance(x,16000); assert v is not None, f"enrol-{i}.wav gave no embedding"; vecs.append(v)
    return vecs
'
case "$MODE" in
enrol)
  for f in "$KD/key" "$VP/voiceprints.sealed"; do [ ! -e "$f" ] || { echo "$f exists; refusing (move both folders aside to start over)" >&2; exit 1; }; done
  for f in "$KD/key" "$VP/voiceprints.sealed"; do git -C "$ROOT" check-ignore -q "$f" || { echo "$f is not git-ignored; refusing" >&2; exit 1; }; done
  umask 077; mkdir -p "$VP" "$KD"; chmod 700 "$VP" "$KD"
  k="$(openssl rand -hex 32)" || k=""
  [ "${#k}" -eq 64 ] || { echo "could not generate the key (openssl failed)" >&2; exit 1; }
  printf '%s\n' "$k" > "$KD/key.tmp" && mv "$KD/key.tmp" "$KD/key"; k=""
  run -v "$VP:/vp" -v "$KD:/vpk:ro" "$IMG" python -c "$LOAD$CLIPS
from synapse.callstate.voiceprints import VoicePrints, read_key_file
vecs=clips()
VoicePrints(path='/vp/voiceprints.sealed',key=read_key_file('/vpk/key')).enrol(sys.argv[1],vecs)
print(f'enrolled {sys.argv[1]} from {len(vecs)} clips')" "$CID" || { rm -f "$KD/key" "$VP/voiceprints.sealed"; exit 1; }  # no store without its key, no key without a store: a rerun starts clean
  chmod 600 "$KD/key" "$VP/voiceprints.sealed"
  ;;
reenrol|replace)
  for f in "$KD/key" "$VP/voiceprints.sealed"; do
    [ -f "$f" ] || { echo "$f is missing; refusing (reenrol never makes a key or a store: run enrol once, see docs/3-test-callers.md)" >&2; exit 1; }
  done
  for i in 1 2 3; do
    [ -r "$WAV/enrol-$i.wav" ] || { echo "$WAV/enrol-$i.wav is missing; refusing: C2001 stays unenrolled (make the WAVs with scripts/demo_caller_wavs.sh)" >&2; exit 1; }
  done
  # VoicePrints.enrol replaces the store atomically (temp file in the folder, fsync, rename; mode 600): a failure leaves the old store whole
  run -v "$VP:/vp" -v "$KD:/vpk:ro" "$IMG" python -c "$LOAD$CLIPS
from pathlib import Path
from synapse.callstate.voiceprints import VoicePrints
vp=VoicePrints.load(Path('/vp/voiceprints.sealed'),'/vpk/key')
if sys.argv[2]=='reenrol' and vp.has(sys.argv[1]): print('already enrolled'); sys.exit(0)
vp.enrol(sys.argv[1],clips()); print('re-enrolled')" "$CID" "$MODE"
  chmod 600 "$VP/voiceprints.sealed"
  ;;
check)
  S="$(cd "${3:?usage: $0 check WAV_DIR STRANGER_WAV_DIR}" && pwd)"
  run -v "$VP:/run/demo/voiceprint:ro" -v "$KD:/run/demo/voiceprint-key:ro" -v "$S:/stranger:ro" "$IMG" python -c "$LOAD
from pathlib import Path
from synapse.callstate.voiceprints import VoicePrints, DEFAULT_THRESHOLD as T
from synapse.voiceprint.audio import opus_roundtrip
vp=VoicePrints.load(Path('/run/demo/voiceprint/voiceprints.sealed'),'/run/demo/voiceprint-key/key')
cid=sys.argv[1]; ok=True
for name,p,want in (('same voice','/wav/id.wav',True),('stranger','/stranger/id.wav',False)):
    for opus in (False,True):
        x=pcm(p); x=opus_roundtrip(x) if opus else x
        v=E.embed_utterance(x,16000); assert v is not None, f'{p} gave no embedding (under 1.5 s after trim)'
        s=vp.score(cid,v); good=(s is not None and s>=T)==want; ok&=good
        print(f\"{'pass' if good else 'FAIL'} {name}{' (opus)' if opus else ''}: {'not enrolled' if s is None else f'margin {s-T:+.3f}'}\")
sys.exit(0 if ok else 1)" "$CID"
  ;;
*) echo "usage: $0 enrol WAV_DIR | reenrol WAV_DIR | replace WAV_DIR | check WAV_DIR STRANGER_WAV_DIR" >&2; exit 64 ;;
esac
