# Sourced by demo_reseed.sh, demo_customer.sh and seed_bank.sh (ROOT set): which store call-state uses, and how a throwaway container reaches it.
# STORE_BACKEND=postgres: the container joins callstate-postgres's network with call-state's own connection keys. The password
# file is mounted, never read here. [CALLSTATE_PG_PASSWORD_SRC=...] [SYNAPSE_PKI_DIR=...]
# the shell's value, else the persisted one (.env, as stack.sh reads it)
STORE="${STORE_BACKEND:-$(sed -n 's/^STORE_BACKEND=//p' "$ROOT/.env" 2>/dev/null | head -1 | tr -d "\"'")}"
if grep -q '^STORE_BACKEND=' "$ROOT/.env" 2>/dev/null; then STORE="${STORE:-sqlite}"; else STORE="${STORE:-postgres}"; fi  # no line: stack.sh's default
P="${COMPOSE_PROJECT:-synapse}"  # the compose project: container and volume names derive from it
case "$STORE" in sqlite | postgres) ;; *) echo "STORE_BACKEND must be sqlite or postgres" >&2; exit 2 ;; esac
PGPW="${CALLSTATE_PG_PASSWORD_SRC:-$ROOT/.secrets/callstate/pg_password}"
PGTLS="${SYNAPSE_PKI_DIR:-$ROOT/.pki}/live/callstate-client"
PGMTLS=0

# store_check "<running container names>": refuses, before any change, a shell whose backend is not the stack's. A SQLite run
# against a stack that moved to Postgres would change a file nothing reads and report success.
store_check() {
  # call-state's own setting says which store it reads (also while stopped): its Postgres can be up while it is still on SQLite.
  # Only with no call-state container does the Postgres container decide.
  running=sqlite
  if env="$(command podman inspect "$P-callstate-1" --format '{{range .Config.Env}}{{println .}}{{end}}' 2>/dev/null)"; then
    if printf '%s\n' "$env" | grep -qx 'STORE_BACKEND=postgres'; then running=postgres; fi
  elif printf '%s\n' "$1" | grep -qx "$P-callstate-postgres-1"; then running=postgres
  fi
  [ "$STORE" != postgres ] || printf '%s\n' "$1" | grep -qx "$P-callstate-postgres-1" \
    || { echo "$P-callstate-postgres-1 is not running, so nothing was changed" >&2; exit 1; }
  [ "$running" = "$STORE" ] || { echo "the running stack's store is $running but this shell has STORE_BACKEND=$STORE, so nothing was changed" >&2; exit 1; }
  [ "$STORE" = postgres ] || return 0
  if [ "${STACK_MTLS:-0}" = 1 ] || printf '%s\n' "$1" | grep -qx "$P-langfuse-tls-1"; then PGMTLS=1; fi
  [ -f "$PGPW" ] || { echo "no Postgres password file at $PGPW (CALLSTATE_PG_PASSWORD_SRC), so nothing was changed" >&2; exit 1; }
  [ "$PGMTLS" = 0 ] || [ -d "$PGTLS" ] || { echo "no client certificate folder $PGTLS (SYNAPSE_PKI_DIR), so nothing was changed" >&2; exit 1; }
}

# pg_run CONTAINER_NAME [podman run arguments...] IMAGE COMMAND...
pg_run() {
  n="$1"; shift
  [ "$PGMTLS" = 0 ] || set -- -e CALLSTATE_PG_SSLMODE=verify-full -e CALLSTATE_PG_SSLROOTCERT=/run/synapse/tls/client/ca.crt \
    -e CALLSTATE_PG_SSLCERT=/run/synapse/tls/client/tls.crt -e CALLSTATE_PG_SSLKEY=/run/synapse/tls/client/tls.key \
    -v "$PGTLS":/run/synapse/tls/client:ro "$@"
  command podman run --rm --name "$n" --network synapse_csdb --read-only --tmpfs /tmp --user app -e STORE_BACKEND=postgres \
    -e CALLSTATE_PG_HOST=db.callstate -e CALLSTATE_PG_DBNAME=callstate -e CALLSTATE_PG_USER=callstate \
    -e CALLSTATE_PG_PASSWORD_FILE=/run/secrets/callstate_pg_password -v "$PGPW":/run/secrets/callstate_pg_password:ro "$@"
}
