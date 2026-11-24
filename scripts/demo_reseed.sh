#!/bin/sh
# Reseed demo callers C2001..C2003 on the live bank, in throwaway containers only. Prints names and counts, never secrets.
# Usage: DEMO_RESEED_CONFIRM=1 [SECRETS_DIR=...] [APP_IMAGE=...] [BACKUP_DIR=...] scripts/demo_reseed.sh
# The app image must hold the card_orders fix (see demos/reseed-demo-callers.md).
set -eu
[ "${DEMO_RESEED_CONFIRM:-}" = 1 ] || { echo "set DEMO_RESEED_CONFIRM=1 to reseed C2001..C2003" >&2; exit 2; }
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
IMG="${APP_IMAGE:-localhost/synapse-app:latest}"
VOL="${STATE_VOLUME:-synapse_callstate_state}"
BK="${BACKUP_DIR:-$ROOT/results/demo-out}"
SECRETS="${SECRETS_DIR:-$ROOT/.secrets/demo}"
SEED="$SECRETS/seed-callers.env"
PEPPER="$SECRETS/dob_pepper"
TS="$(date +%Y%m%d-%H%M%S)"
umask 077
mkdir -p "$BK"
run() { n="$1"; shift; command podman run --rm --name "synapse-reseed-$n-$TS" --network none --read-only --tmpfs /tmp --user app "$@"; }

echo "1/5 backup"
cp -p "$SEED" "$BK/seed-callers-backup-$TS.env"
run backup -v "$VOL":/state:ro -v "$BK":/backup "$IMG" python -c \
  "import sqlite3;s=sqlite3.connect('file:/state/state.db?mode=ro',uri=True);d=sqlite3.connect('/backup/state-backup-$TS.db');s.backup(d);d.close()"
chmod 600 "$BK/state-backup-$TS.db" "$BK/seed-callers-backup-$TS.env"

echo "2/5 reseed"
T="$(mktemp -d)"; trap 'rm -rf "$T"' EXIT
chmod 700 "$T"; cp "$SEED" "$T/seed.env"
# mount the directory: the seed file is replaced by rename, which fails on a single mounted file
run oneshot -e SYNAPSE_DEMO_SEED=1 -e DOB_PEPPER_FILE=/run/demo/dob_pepper -v "$VOL":/state \
  -v "$PEPPER":/run/demo/dob_pepper:ro -v "$T":/out "$IMG" \
  python -m synapse.callstate seed-callers --db /state/state.db --out /out/seed.env --reset >/dev/null

echo "3/5 write seed file"
cp "$T/seed.env" "$SEED.tmp"; chmod 600 "$SEED.tmp"; mv "$SEED.tmp" "$SEED"

echo "4/5 voice consent"
# the reseed cleared voice_consent; call-state grants it (call_id "seed") only at start, so mirror that here for the enrolled
# demo callers (scripts/demo_voice_enrol.sh). call-state reads consent per request, so no restart is needed. No store: nothing to do.
VP="$SECRETS/voiceprint"
if [ -f "$VP/voiceprints.sealed" ]; then
  run consent -v "$VOL":/state -v "$VP":/run/demo/voiceprint:ro "$IMG" python -c "
import sqlite3,time;from pathlib import Path;from synapse.callstate.voiceprints import VoicePrints
vp=VoicePrints.load(Path('/run/demo/voiceprint/voiceprints.sealed'),'/run/demo/voiceprint/key');c=sqlite3.connect('/state/state.db',timeout=30);n=0
for i in ('C2001','C2002','C2003'):
    if vp.has(i) and not c.execute('SELECT 1 FROM voice_consent WHERE customer_id=?',(i,)).fetchone():
        c.execute('INSERT INTO voice_consent(customer_id, call_id, granted_at) VALUES (?,?,?)',(i,'seed',time.time()));n+=1
c.commit();print('consent rows granted',n)" \
    || echo "WARNING: consent grant failed (the reseed and seed file are done): recreate callstate with STACK_DEMO=1 to grant it" >&2
else
  echo "no voiceprint store: skipped"
fi

echo "5/5 verify (counts only)"
run verify -v "$VOL":/state:ro "$IMG" python -c "
import sqlite3;c=sqlite3.connect('file:/state/state.db?mode=ro',uri=True);i=('C2001','C2002','C2003')
print('cards',c.execute('select customer_id,status,count(*) from cards where customer_id in (?,?,?) group by 1,2',i).fetchall())
print('card_orders',c.execute('select count(*) from card_orders where customer_id in (?,?,?)',i).fetchone()[0])"
command podman ps --format '{{.Names}} {{.Status}}' | grep callstate || true
echo "next: clear the callers' memory on the console erasure page"
