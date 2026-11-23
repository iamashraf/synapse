#!/bin/sh
# Reseed demo callers C2001..C2003 on the live bank, in throwaway containers only. Prints names and counts, never secrets.
# Usage: DEMO_RESEED_CONFIRM=1 [SECRETS_DIR=...] [APP_IMAGE=...] [BACKUP_DIR=...] scripts/demo_reseed.sh
# The app image must hold the card_orders fix (see docs/demo/reseed-demo-callers.md).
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

echo "1/4 backup"
cp -p "$SEED" "$BK/seed-callers-backup-$TS.env"
run backup -v "$VOL":/state:ro -v "$BK":/backup "$IMG" python -c \
  "import sqlite3;s=sqlite3.connect('file:/state/state.db?mode=ro',uri=True);d=sqlite3.connect('/backup/state-backup-$TS.db');s.backup(d);d.close()"
chmod 600 "$BK/state-backup-$TS.db" "$BK/seed-callers-backup-$TS.env"

echo "2/4 reseed"
T="$(mktemp -d)"; trap 'rm -rf "$T"' EXIT
chmod 700 "$T"; cp "$SEED" "$T/seed.env"
# mount the directory: the seed file is replaced by rename, which fails on a single mounted file
run oneshot -e SYNAPSE_DEMO_SEED=1 -e DOB_PEPPER_FILE=/run/demo/dob_pepper -v "$VOL":/state \
  -v "$PEPPER":/run/demo/dob_pepper:ro -v "$T":/out "$IMG" \
  python -m synapse.callstate seed-callers --db /state/state.db --out /out/seed.env --reset >/dev/null

echo "3/4 write seed file"
cp "$T/seed.env" "$SEED.tmp"; chmod 600 "$SEED.tmp"; mv "$SEED.tmp" "$SEED"

echo "4/4 verify (counts only)"
run verify -v "$VOL":/state:ro "$IMG" python -c "
import sqlite3;c=sqlite3.connect('file:/state/state.db?mode=ro',uri=True);i=('C2001','C2002','C2003')
print('cards',c.execute('select customer_id,status,count(*) from cards where customer_id in (?,?,?) group by 1,2',i).fetchall())
print('card_orders',c.execute('select count(*) from card_orders where customer_id in (?,?,?)',i).fetchone()[0])"
command podman ps --format '{{.Names}} {{.Status}}' | grep callstate || true
echo "next: clear the callers' memory on the console erasure page"
