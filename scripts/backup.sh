#!/bin/sh
# Nightly backup of the Synapse stores into BACKUP_ROOT/<UTC stamp>/ (0700), then the oldest beyond BACKUP_KEEP are deleted
# (docs/runbooks/backup-restore.md). Prints store names and counts, never content.
# Usage: [BACKUP_ROOT=results/backups] [BACKUP_KEEP=7] [BACKUP_LANGFUSE=1] [BACKUP_CALLSTATE_PG=1] [APP_IMAGE=...] scripts/backup.sh
# Credentials stay out (decision 0110): .secrets, .pki, .env and results/stack/staff_token are never sources. Each store is named
# below; no parent folder is copied. The audit keys under .secrets/audit are read on the host to verify the chain copies, never copied.
# Read-only on the stack: volumes are mounted :ro in throwaway containers (--network none); the Langfuse dump (opt-in) runs
# pg_dump in the running postgres container over its local socket. Never stops, removes or creates a container's volume.
set -eu
ROOT="$(cd "$(dirname "$0")/.." && pwd -P)"
BR="${BACKUP_ROOT:-$ROOT/results/backups}"
KEEP="${BACKUP_KEEP:-7}"
IMG="${APP_IMAGE:-localhost/synapse-app:latest}"
PY="${PYTHON:-$ROOT/.venv/bin/python}"
SECRETS_DIR="${SECRETS_DIR:-$ROOT/.secrets}"
case "$KEEP" in '' | *[!0-9]* | 0) echo "BACKUP_KEEP must be a whole number of at least 1" >&2; exit 2 ;; esac
umask 077
mkdir -p "$BR"; chmod 700 "$BR"
# one run at a time: a second one would take the first one's .partial for a crashed run and prune it
LOCK="$BR/.lock"
mkdir "$LOCK" 2>/dev/null || { echo "another backup is running (if none is, a run crashed: remove $LOCK)" >&2; exit 3; }
trap 'rmdir "$LOCK" 2>/dev/null || true' EXIT
trap 'exit 130' INT TERM
TS="$(date -u +%Y%m%d-%H%M%S)"
while [ -e "$BR/$TS" ]; do sleep 1; TS="$(date -u +%Y%m%d-%H%M%S)"; done  # one folder per stamp: mv into an existing one nests
WORK="$BR/$TS.partial"
mkdir "$WORK"
rc=0
stores=""

# name kind source required-file; kind bind = a host folder, vol = a podman volume (demo-only volumes are optional)
STORES="memory bind results/stack/memory memory.db
callstate-data bind results/stack/callstate -
callstate-state vol synapse_callstate_state state.db
callstate-audit vol synapse_callstate-audit -
console vol synapse_console_data console.sqlite3
knowledge vol synapse_knowledge-data -
studio vol synapse_studio-data studio.db
studio-audit vol synapse_studio-audit -
tools-audit opt synapse_tools-audit -
retrieval opt synapse_retrieval_cfg -"

note() { stores="$stores${stores:+,}\"$1\":\"$2\""; echo "$1 $2"; }

while read -r name kind src need; do
  out="$WORK/$name"
  case "$kind" in
    bind)
      if [ ! -d "$ROOT/$src" ]; then note "$name" missing; rc=1; continue; fi
      "$PY" "$ROOT/scripts/backup_store.py" snapshot "$ROOT/$src" "$out" </dev/null >/dev/null || { note "$name" failed; rc=1; continue; } ;;
    vol | opt)
      if ! command podman volume exists "$src" </dev/null 2>/dev/null; then  # never `-v` an absent name: podman would create an empty volume
        if [ "$kind" = opt ]; then note "$name" absent; else note "$name" missing; rc=1; fi
        continue
      fi
      mkdir -m 700 "$out"
      command podman run --rm --name "synapse-backup-$name-$TS" --network none --read-only --tmpfs /tmp --user app \
        -v "$src":/src:ro -v "$out":/out -v "$ROOT/scripts/backup_store.py":/opt/backup_store.py:ro \
        "$IMG" python /opt/backup_store.py snapshot /src /out </dev/null >/dev/null || { note "$name" failed; rc=1; continue; } ;;
  esac
  if [ "$need" != - ] && [ ! -f "$out/$need" ]; then note "$name" missing; rc=1; continue; fi
  note "$name" ok
done <<EOF
$STORES
EOF

# the chain copies are verified with the keys read in place; the manifest records ok, set_aside, unused, broken, no_keys or missing
# (decision 0120); broken, no_keys or missing fails the run, and the backup is still kept. Fields: key name, log dir in the backup, chain that must be there (- for any). call-state writes callstate/,
# the studio the volume root, each tools worker chain/w-<pid>-<hex> (demo only: an absent volume is not listed)
audit=""
while read -r c dir expect; do
  if [ "$c" = tools ] && [ ! -d "$WORK/tools-audit" ]; then continue; fi
  if [ "$expect" = - ]; then expect=; fi
  if [ "$c" = tools ] && [ -z "$(find "$WORK/tools-audit" -type f)" ]; then r=unused  # never written
  elif [ ! -d "$WORK/$dir" ]; then r=missing
  elif [ ! -d "$SECRETS_DIR/audit/$c" ]; then r=no_keys
  else
    set +e; "$PY" "$ROOT/scripts/audit_verify.py" verify --log-dir "$WORK/$dir" ${expect:+--expect "$expect"} --key-dir "$SECRETS_DIR/audit/$c" </dev/null >/dev/null 2>&1; v=$?; set -e
    case "$v" in 0) r=ok ;; 2) r=set_aside ;; *) r=broken ;; esac
  fi
  case "$r" in broken | no_keys | missing) rc=1 ;; esac
  audit="$audit${audit:+,}\"$c\":\"$r\""; echo "audit $c $r"
done <<EOF
callstate callstate-audit callstate
studio studio-audit .
tools tools-audit/chain -
EOF

lf=skipped
if [ "${BACKUP_LANGFUSE:-0}" = 1 ]; then  # shared with sibling project: a read-only dump, Postgres only (ClickHouse and MinIO are not covered)
  mkdir -m 700 "$WORK/langfuse"
  if command podman exec synapse-langfuse-postgres-1 pg_dump -U postgres --format=custom postgres </dev/null > "$WORK/langfuse/postgres.dump"; then
    chmod 600 "$WORK/langfuse/postgres.dump"; lf=ok
  else lf=failed; rc=1; fi
  echo "langfuse $lf"
fi

cs=skipped
# on a Postgres store (the persisted STORE_BACKEND line of .env, that key only) the dump is not optional: state.db is the old copy
if grep -Eq "^STORE_BACKEND=['\"]?postgres" "$ROOT/.env" 2>/dev/null; then BACKUP_CALLSTATE_PG=1; fi
if [ "${BACKUP_CALLSTATE_PG:-0}" = 1 ]; then  # call-state's own Postgres (STORE_BACKEND=postgres): a custom-format dump over its socket
  if sh "$ROOT/scripts/callstate_pg.sh" dump "$WORK/callstate-pg" </dev/null >/dev/null \
    && sh "$ROOT/scripts/callstate_pg.sh" voice "$WORK/callstate-pg" </dev/null; then cs=ok; else cs=failed; rc=1; fi
  echo "callstate-pg $cs"
fi

status=ok; [ "$rc" = 0 ] || status=failed
printf '{"taken_at":"%s","status":"%s","stores":{%s},"audit":{%s},"langfuse":"%s","callstate_pg":"%s"}\n' \
  "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$status" "$stores" "$audit" "$lf" "$cs" > "$WORK/manifest.json"
chmod 600 "$WORK/manifest.json"
mv "$WORK" "$BR/$TS"
echo "backup $status: $BR/$TS"

# keep the newest BACKUP_KEEP good backups and at most BACKUP_KEEP failed ones newer than the oldest of those; delete the rest
# and every .partial left by a crashed run. Each deleted one held erased text until now (decision 0120). Good and failed are
# counted apart, so failed runs never push out good ones.
n=0
f=0
ls -1 "$BR" | grep -E '^[0-9]{8}-[0-9]{6}$' | sort -r | while read -r d; do
  if [ "$n" -ge "$KEEP" ]; then rm -rf "${BR:?}/$d"; echo "pruned $d"; continue; fi
  if grep -q '"status":"ok"' "$BR/$d/manifest.json" 2>/dev/null; then n=$((n + 1))  # an if: a false && would end set -e here
  elif [ "$f" -ge "$KEEP" ]; then rm -rf "${BR:?}/$d"; echo "pruned $d"
  else f=$((f + 1)); fi
done
ls -1 "$BR" | grep -E '^[0-9]{8}-[0-9]{6}[.]partial$' | while read -r d; do rm -rf "${BR:?}/$d"; echo "pruned $d"; done
exit "$rc"
