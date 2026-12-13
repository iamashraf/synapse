#!/bin/sh
# A throwaway demo customer on the live demo bank, in throwaway containers only. Credentials go to the seed file, never to the terminal.
# Usage: DEMO_CUSTOMER_CONFIRM=1 scripts/demo_customer.sh add "Lena Demo"     prints the new id; one debit card, a made-up contact
#        DEMO_CUSTOMER_CONFIRM=1 scripts/demo_customer.sh remove C3005        only a customer `add` made (call-state refuses any other)
# STORE_BACKEND=postgres (shell or .env; scripts/demo_store.sh): the same commands against call-state's Postgres.
# env: APP_IMAGE, STATE_VOLUME, AUDIT_VOLUME, STACK_NETWORK, SECRETS_DIR. The image must hold remove-customer.
# A spec takes the customer with DEMO_PERSONA="Lena Demo". More: docs/3-test-callers.md, Throwaway customers.
set -eu
usage() { echo 'usage: DEMO_CUSTOMER_CONFIRM=1 scripts/demo_customer.sh add "<Name Demo>" | remove <customer id>' >&2; exit 2; }
[ $# -eq 2 ] || usage
case "$1" in add|remove) ;; *) usage ;; esac
[ "${DEMO_CUSTOMER_CONFIRM:-}" = 1 ] || { echo "set DEMO_CUSTOMER_CONFIRM=1 to $1 a demo customer" >&2; exit 2; }
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
P="${COMPOSE_PROJECT:-synapse}"
IMG="${APP_IMAGE:-localhost/synapse-app:latest}"
VOL="${STATE_VOLUME:-${P}_callstate_state}"
SECRETS="${SECRETS_DIR:-$ROOT/.secrets/demo}"
SEED="$SECRETS/seed-callers.env"
umask 077
T="$(mktemp -d)"; trap 'rm -rf "$T"' EXIT
cp "$SEED" "$T/seed.env"  # mount the directory: the seed file is replaced by rename, which fails on a single mounted file
. "$ROOT/scripts/demo_store.sh"
names="$(command podman ps --format '{{.Names}}')" || { echo "podman ps failed: nothing was changed" >&2; exit 1; }
store_check "$names"
# run NETWORK [podman run arguments...]: on Postgres also callstate-postgres's network, and no state volume
run() {
  net="$1"; shift
  set -- --cap-drop all --security-opt no-new-privileges -e SYNAPSE_DEMO_SEED=1 -v "$T":/out "$@"
  if [ "$STORE" = postgres ]; then
    [ "$net" = none ] || set -- --network "$net" "$@"
    pg_run "synapse-demo-customer-$$" "$@"
  else
    command podman run --rm --name "synapse-demo-customer-$$" --network "$net" --read-only --tmpfs /tmp --user app -v "$VOL":/state "$@"
  fi
}

rc=0
if [ "$1" = add ]; then
  run none -e DOB_PEPPER_FILE=/run/demo/dob_pepper -v "$SECRETS/dob_pepper:/run/demo/dob_pepper:ro" "$IMG" \
    python -m synapse.callstate add-customer --db /state/state.db --out /out/seed.env --name "$2" || rc=$?
else
  # call-state's own settings: memory's erase (staff token, and its client certificate on an mTLS stack), the voiceprint
  # store, and the audit volume (the removal writes /audit/demo-admin; call-state's own chain is not touched)
  if printf '%s\n' "$names" | grep -qx "$P-langfuse-tls-1"; then
    set -- "$@" -e MEMORY_URL=https://memory:8801 -e TLS_CLIENT_DIR=/run/synapse/tls/client
    # on Postgres pg_run mounts that folder already
    [ "$STORE" = postgres ] || set -- "$@" -v "$ROOT/.pki/live/callstate-client:/run/synapse/tls/client:ro"
  else
    set -- "$@" -e MEMORY_URL=http://memory:8801
  fi
  id="$2"; shift 2
  if [ -f "$SECRETS/voiceprint/voiceprints.sealed" ]; then
    set -- "$@" -e VOICEPRINT_SEED=/run/demo/voiceprint/voiceprints.sealed -e VOICEPRINT_KEY_FILE=/run/demo/voiceprint-key/key \
      -v "$SECRETS/voiceprint:/run/demo/voiceprint" -v "$SECRETS/voiceprint-key:/run/demo/voiceprint-key:ro"
  fi
  run "${STACK_NETWORK:-${P}_offline}" "$@" \
    -e STAFF_TOKEN_FILE=/run/secrets/staff_token -v "$ROOT/results/stack/staff_token:/run/secrets/staff_token:ro" \
    -e AUDIT_DIR=/audit -e AUDIT_KEY_DIR=/run/audit-keys -v "${AUDIT_VOLUME:-${P}_callstate-audit}":/audit \
    -v "$ROOT/.secrets/audit/callstate:/run/audit-keys:ro" "$IMG" \
    python -m synapse.callstate remove-customer --db /state/state.db --out /out/seed.env --id "$id" || rc=$?
fi
# keep the new seed file whenever the bank changed: success, or 3 (removed, but the audit outcome row is missing)
[ "$rc" = 0 ] || [ "$rc" = 3 ] || exit "$rc"
cp "$T/seed.env" "$SEED.tmp"; chmod 600 "$SEED.tmp"; mv "$SEED.tmp" "$SEED"
exit "$rc"
