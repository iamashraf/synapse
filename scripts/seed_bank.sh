#!/bin/sh
# The sample bank's customers or test callers, inserted by call-state's own one-shot in a throwaway container. Prints counts, never secrets.
# Usage: scripts/seed_bank.sh bank | callers [--reset]      (scripts/seed bank and callers run this)
#   bank: C1001, C1002 (seed-bank). callers: the missing C2001..C2006 (seed-callers --add); --reset replaces C2001..C2003.
# Credentials go to $SEED_BANK_DIR/bank.env (default .secrets/seed/bank, mode 600), sections bank and callers. The one-shot mounts
# that folder (the file is replaced by rename). env: APP_IMAGE, STATE_VOLUME, SECRETS_DIR (the DOB pepper), STORE_BACKEND=postgres.
set -eu
case "$*" in
  bank) CMD=seed-bank; ARGS="" ;;
  callers) CMD=seed-callers; ARGS=--add ;;
  "callers --reset") CMD=seed-callers; ARGS=--reset ;;
  *) echo "usage: scripts/seed_bank.sh bank | callers [--reset]" >&2; exit 2 ;;
esac
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
P="${COMPOSE_PROJECT:-synapse}"
IMG="${APP_IMAGE:-localhost/synapse-app:latest}"
VOL="${STATE_VOLUME:-${P}_callstate_state}"
OUT="${SEED_BANK_DIR:-$ROOT/.secrets/seed/bank}"
PEPPER="${SECRETS_DIR:-$ROOT/.secrets/demo}/dob_pepper"
[ -f "$PEPPER" ] || { echo "no DOB pepper at $PEPPER: start the demo stack once (it makes the file), nothing was changed" >&2; exit 2; }
umask 077
mkdir -p "$OUT"; chmod 700 "$OUT"
. "$ROOT/scripts/demo_store.sh"
names="$(command podman ps --format '{{.Names}}')" || { echo "podman ps failed: nothing was changed" >&2; exit 1; }
store_check "$names"
set -- --cap-drop all --security-opt no-new-privileges -e SYNAPSE_DEMO_SEED=1 -e DOB_PEPPER_FILE=/run/demo/dob_pepper \
  -v "$PEPPER":/run/demo/dob_pepper:ro -v "$OUT":/out "$IMG" \
  python -m synapse.callstate "$CMD" --db /state/state.db --out /out/bank.env $ARGS
if [ "$STORE" = postgres ]; then
  pg_run "synapse-$CMD-$$" "$@"
else
  # offline: the one-shot only writes the state volume
  command podman run --rm --name "synapse-$CMD-$$" --network none --read-only --tmpfs /tmp --user app -v "$VOL":/state "$@"
fi
