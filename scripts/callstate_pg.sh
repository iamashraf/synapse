#!/bin/sh
# Operate call-state's Postgres (service callstate-postgres) from the host. Everything goes through `podman exec` on the container's
# own socket, as its postgres user (pg_hba: peer), so no password is read, printed or passed as an argument here.
#   callstate_pg.sh bootstrap          create the callstate role and database, or re-apply the role password from its file (idempotent)
#   callstate_pg.sh dump [DIR]         pg_dump --format=custom of the callstate database into DIR (mode 700; default
#                                      results/backups/callstate-pg), one mode-600 file per run; prints its path
#   callstate_pg.sh restore FILE DB    restore a dump into a NEW database DB, made here and owned by callstate. Never into callstate
#                                      or an existing database: a restore never writes the live store. Swapping it in is a manual step.
# CALLSTATE_PG_CONTAINER names the container (default synapse-callstate-postgres-1).
set -eu
ROOT="$(cd "$(dirname "$0")/.." && pwd -P)"
C="${CALLSTATE_PG_CONTAINER:-synapse-callstate-postgres-1}"
cmd="${1:-}"
[ $# -gt 0 ] && shift

case "$cmd" in
  bootstrap)
    command podman exec "$C" sh /var/lib/postgres/initdb/10-callstate-bootstrap.sh ;;
  dump)
    dir="${1:-$ROOT/results/backups/callstate-pg}"
    umask 077
    mkdir -p "$dir"; chmod 700 "$dir"
    f="$dir/callstate-$(date -u +%Y%m%d-%H%M%S).dump"
    if command podman exec "$C" pg_dump -h /tmp -U postgres --format=custom callstate </dev/null > "$f.partial"; then
      mv "$f.partial" "$f"; echo "$f"
    else
      rm -f "$f.partial"; echo "dump failed; no file written" >&2; exit 1
    fi ;;
  restore)
    [ $# -eq 2 ] || { echo "usage: $0 restore FILE NEW_DATABASE" >&2; exit 2; }
    file="$1"; db="$2"
    [ -f "$file" ] || { echo "restore: $file is not a file" >&2; exit 2; }
    case "$db" in callstate | postgres | template0 | template1) echo "restore: refusing $db (a restore goes into a new database only)" >&2; exit 2 ;; esac
    printf '%s' "$db" | grep -Eqx '[a-z_][a-z0-9_]{0,62}' || { echo "restore: database name must match [a-z_][a-z0-9_]{0,62}" >&2; exit 2; }
    # createdb fails on an existing name, so nothing that exists is ever written
    command podman exec "$C" createdb -h /tmp -U postgres -O callstate "$db" </dev/null
    if ! command podman exec -i "$C" pg_restore -h /tmp -U postgres --no-owner --role=callstate --exit-on-error -d "$db" < "$file"; then
      echo "restore failed; dropping the half-restored $db" >&2
      command podman exec "$C" dropdb -h /tmp -U postgres "$db" </dev/null || echo "could not drop $db" >&2
      exit 1
    fi
    echo "restored into $db" ;;
  *)
    echo "usage: $0 bootstrap | dump [DIR] | restore FILE NEW_DATABASE" >&2; exit 64 ;;
esac
