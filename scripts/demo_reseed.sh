#!/bin/sh
# Reseed demo callers on the live bank, in throwaway containers only. Prints names and counts, never secrets.
# Usage: DEMO_RESEED_CONFIRM=1 [SECRETS_DIR=...] [APP_IMAGE=...] [BACKUP_DIR=...] [VOICE_WAV_DIR=...] [DEMO_RESEED_NO_RECREATE=1] scripts/demo_reseed.sh [add-callers|all]
#   no mode: reset C2001..C2003; all: reset all six; add-callers: seed only the missing fresh callers (C2004..C2006), change
#   nothing else, and skip every voice step (no erase first, no WAVs, no recreate).
# The app image must hold the card_orders fix (see demos/reseed-demo-callers.md). Erase C2001..C2003 on the console first.
# With a voiceprint store, step 4 re-enrols C2001 (scripts/demo_voice_enrol.sh reenrol) and, only if it did, the last step recreates
# call-state (STACK_DEMO=1 scripts/stack.sh recreate callstate, which keeps its stale-image guard) so it loads the store.
# STORE_BACKEND=postgres (scripts/demo_store.sh): the backup is a pg_dump, the writes go through call-state's write lock on its
# Postgres, and call-state is restarted, not recreated: stack.sh does not layer the Postgres overlay.
set -eu
case "${1:-}" in
  "") FLAGS=--reset ;;
  add-callers) FLAGS=--add ;;
  all) FLAGS="--reset --all" ;;
  *) echo "usage: scripts/demo_reseed.sh [add-callers|all]" >&2; exit 2 ;;
esac
[ "${DEMO_RESEED_CONFIRM:-}" = 1 ] || { echo "set DEMO_RESEED_CONFIRM=1 to run seed-callers $FLAGS" >&2; exit 2; }
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
IMG="${APP_IMAGE:-localhost/synapse-app:latest}"
VOL="${STATE_VOLUME:-synapse_callstate_state}"
BK="${BACKUP_DIR:-$ROOT/results/demo-out}"
SECRETS="${SECRETS_DIR:-$ROOT/.secrets/demo}"
SEED="$SECRETS/seed-callers.env"
PEPPER="$SECRETS/dob_pepper"
VP="$SECRETS/voiceprint"
KD="$SECRETS/voiceprint-key"
WAVS="${VOICE_WAV_DIR:-$ROOT/results/demo-out/wav-voice}"
TS="$(date +%Y%m%d-%H%M%S)"
umask 077
mkdir -p "$BK"
voice_store() { [ "$FLAGS" != --add ] && [ -f "$VP/voiceprints.sealed" ]; }  # --add leaves C2001..C2003 as they are, voice included
run() { n="$1"; shift; command podman run --rm --name "synapse-reseed-$n-$TS" --network none --read-only --tmpfs /tmp --user app "$@"; }
. "$ROOT/scripts/demo_store.sh"
# a container that can write the store
store_run() { n="$1"; shift; if [ "$STORE" = postgres ]; then pg_run "synapse-reseed-$n-$TS" "$@"; else run "$n" -v "$VOL":/state "$@"; fi; }

# before any change: after an erasure C2001 must be re-enrolled, and a reseed that cannot do it would leave C2001 unenrolled unnoticed
if voice_store; then
  if [ ! -f "$KD/key" ]; then
    if [ -f "$VP/key" ]; then
      echo "the voiceprint key is still in $VP: C2001 cannot be re-enrolled, so nothing was changed. Do the one-time key move first (demos/reseed-demo-callers.md)" >&2
    else
      echo "no voiceprint key at $KD/key: C2001 cannot be re-enrolled, so nothing was changed (see demos/reseed-demo-callers.md, Voice enrolment)" >&2
    fi
    exit 1
  fi
  for i in 1 2 3; do
    [ -r "$WAVS/enrol-$i.wav" ] || { echo "no $WAVS/enrol-$i.wav: C2001 cannot be re-enrolled, so nothing was changed. Make the WAVs (demos/reseed-demo-callers.md, Voice enrolment) or set VOICE_WAV_DIR" >&2; exit 1; }
  done
fi
# a re-enrol ends with a recreate of call-state, on the overlays the running stack uses (as scripts/synapse rotate checks): a plain
# recreate of an mTLS stack would drop the mTLS overlay, and the stack mounts this checkout's .secrets/demo. Checked here, before any change,
# so a refusal never leaves a reseeded bank with a store call-state has not loaded. A podman that does not answer refuses (fails closed).
mtls="${STACK_MTLS:-0}"; want="$mtls"
names="$(command podman ps --format '{{.Names}}')" \
  || { echo "podman ps failed: cannot tell which store and overlays the stack runs, so nothing was changed" >&2; exit 1; }
store_check "$names"
if voice_store && [ "${DEMO_RESEED_NO_RECREATE:-}" != 1 ]; then
  if [ "$STORE" = sqlite ]; then
    if printf '%s\n' "$names" | grep -q '^synapse-'; then
      if printf '%s\n' "$names" | grep -qx 'synapse-langfuse-tls-1'; then want=1; else want=0; fi
    fi
    [ "$want" = "$mtls" ] || { echo "the running stack uses STACK_MTLS=$want but this shell has STACK_MTLS=$mtls, so nothing was changed. Rerun with STACK_MTLS=$want" >&2; exit 1; }
  fi
  [ "$(cd "$SECRETS" && pwd -P)" = "$(cd "$ROOT/.secrets/demo" 2>/dev/null && pwd -P || true)" ] \
    || { echo "call-state mounts $ROOT/.secrets/demo, not $SECRETS, so nothing was changed. Run the reseed from the checkout that holds the store, or set DEMO_RESEED_NO_RECREATE=1" >&2; exit 1; }
fi
if [ "$STORE" = postgres ]; then cmd="podman restart synapse-callstate-1"; else cmd="STACK_DEMO=1 STACK_MTLS=$want scripts/stack.sh recreate callstate"; fi

echo "1/6 backup"
cp -p "$SEED" "$BK/seed-callers-backup-$TS.env"
chmod 600 "$BK/seed-callers-backup-$TS.env"
if [ "$STORE" = postgres ]; then
  sh "$ROOT/scripts/callstate_pg.sh" dump "$BK"
else
  run backup -v "$VOL":/state:ro -v "$BK":/backup "$IMG" python -c \
    "import sqlite3;s=sqlite3.connect('file:/state/state.db?mode=ro',uri=True);d=sqlite3.connect('/backup/state-backup-$TS.db');s.backup(d);d.close()"
  chmod 600 "$BK/state-backup-$TS.db"
fi

echo "2/6 seed-callers $FLAGS"
T="$(mktemp -d)"; trap 'rm -rf "$T"' EXIT
chmod 700 "$T"; cp "$SEED" "$T/seed.env"
# mount the directory: the seed file is replaced by rename, which fails on a single mounted file
store_run oneshot -e SYNAPSE_DEMO_SEED=1 -e DOB_PEPPER_FILE=/run/demo/dob_pepper \
  -v "$PEPPER":/run/demo/dob_pepper:ro -v "$T":/out "$IMG" \
  python -m synapse.callstate seed-callers --db /state/state.db --out /out/seed.env $FLAGS >/dev/null

echo "3/6 write seed file"
cp "$T/seed.env" "$SEED.tmp"; chmod 600 "$SEED.tmp"; mv "$SEED.tmp" "$SEED"

echo "4/6 voice re-enrol"
reenrolled=0; voice="no voiceprint store"; [ "$FLAGS" != --add ] || voice="add-callers, voice untouched"
if voice_store; then
  out="$(SECRETS_DIR="$SECRETS" APP_IMAGE="$IMG" "$ROOT/scripts/demo_voice_enrol.sh" reenrol "$WAVS")" \
    || { echo "voice re-enrol failed: C2001 is NOT enrolled (the reseed and seed file are done). Fix the cause and rerun the reseed" >&2; exit 1; }
  printf '%s\n' "$out"
  if printf '%s\n' "$out" | grep -qx 're-enrolled'; then reenrolled=1; voice="C2001 voice re-enrolled"; else voice="C2001 already enrolled"; fi
else
  echo "no voiceprint store: skipped"
fi

echo "5/6 voice consent"
# the reseed cleared voice_consent; call-state grants it (call_id "seed") only at start, so mirror that here for the enrolled
# demo callers (scripts/demo_voice_enrol.sh). call-state reads consent per request, so no restart is needed. No store: nothing to do.
if voice_store; then
  store_run consent -v "$VP":/run/demo/voiceprint:ro -v "$KD":/run/demo/voiceprint-key:ro "$IMG" \
    python -m synapse.callstate grant-consent --store /run/demo/voiceprint/voiceprints.sealed --key /run/demo/voiceprint-key/key --db /state/state.db \
    || echo "WARNING: consent grant failed (the reseed and seed file are done): recreate callstate with STACK_DEMO=1 (Postgres: restart it) to grant it" >&2
else
  echo "no voiceprint store: skipped"
fi

echo "6/6 verify (counts only)"
if [ "$STORE" = postgres ]; then
  pg_run "synapse-reseed-verify-$TS" "$IMG" python -m synapse.callstate demo-counts
else
  run verify -v "$VOL":/state:ro "$IMG" python -c "
import sqlite3;from synapse.callstate.demo_seed import IDS as i;q=','.join('?'*len(i))
c=sqlite3.connect('file:/state/state.db?mode=ro',uri=True)
print('cards',c.execute(f'select customer_id,status,count(*) from cards where customer_id in ({q}) group by 1,2',i).fetchall())
print('card_orders',c.execute(f'select customer_id,count(*) from card_orders where customer_id in ({q}) group by 1',i).fetchall())"
fi
command podman ps --format '{{.Names}} {{.Status}}' | grep callstate || true

[ "$reenrolled" = 1 ] || { echo "done; $voice, call-state not recreated"; exit 0; }
# call-state reloads a changed store on read, but one that started with no store holds none: the recreate makes it load the file
if [ "${DEMO_RESEED_NO_RECREATE:-}" = 1 ]; then
  echo "DEMO_RESEED_NO_RECREATE=1: call-state was not recreated; if it started with no store it has not loaded this one. Run: $cmd"
  echo "done; C2001 voice re-enrolled, call-state not recreated"
  exit 0
fi
if [ "$STORE" = postgres ]; then
  echo "restart callstate (it loads the re-enrolled store)"
  command podman restart synapse-callstate-1 >/dev/null \
    || { echo "restart failed: C2001 is enrolled in the store but call-state has not loaded it. Run: $cmd" >&2; exit 1; }
  echo "done; C2001 voice re-enrolled"
  exit 0
fi
echo "recreate callstate (it loads the re-enrolled store)"
STACK_DEMO=1 STACK_MTLS="$want" "$ROOT/scripts/stack.sh" recreate callstate \
  || { echo "recreate callstate failed: C2001 is enrolled in the store but call-state has not loaded it. Fix the cause, then run: $cmd" >&2; exit 1; }
echo "done; C2001 voice re-enrolled"
