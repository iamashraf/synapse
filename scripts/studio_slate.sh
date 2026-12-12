#!/bin/sh
# Make, pick, list or seed a studio slate: a separate studio DB (/data/slates/<name>/studio.db on volume synapse_studio-data) and
# bundle folder (/published/slates/<name> on synapse_studio-published), so a clean studio needs no volume reset. "main" is the
# original /data/studio.db and /published; it is never touched. Nothing here deletes, overwrites or resets anything.
# Usage: scripts/studio_slate.sh new <name> [--from <slate>] | use <name> | status | list | seed [<overlay_dir>]
# `use` only prints; stack.sh does not remember STUDIO_DB_PATH, so export it again before every later up or recreate.
set -eu
C=synapse-studio-1
usage() { echo "usage: $0 new <name> [--from <slate>] | use <name> | status | list | seed [<overlay_dir>]" >&2; exit 2; }
valid() { printf '%s' "$1" | grep -Eq '^[a-z][a-z0-9_]{0,31}$' && [ "$1" != main ] || { echo "bad slate name '$1': ^[a-z][a-z0-9_]{0,31}\$, and 'main' is reserved" >&2; exit 2; }; }
# runs as the container's own user (app); python -I ignores the environment and the current folder
pyx() { podman exec "$C" python -I -c "$@"; }
# DB file of a slate inside the container
dbpath() { if [ "$1" = main ]; then echo /data/studio.db; else echo "/data/slates/$1/studio.db"; fi; }

cmd="${1-}"; [ $# -eq 0 ] || shift
case "$cmd" in
new)
  [ $# -ge 1 ] || usage
  name="$1"; shift; src=""
  if [ $# -gt 0 ]; then [ $# -eq 2 ] && [ "$1" = --from ] || usage; src="$2"; fi
  valid "$name"
  [ -z "$src" ] || { [ "$src" = main ] || valid "$src"; src="$(dbpath "$src")"; }
  # mkdir without exist_ok: an existing slate is refused, never reused. backup() is online-safe for a running studio.
  pyx 'import os, sqlite3, sys
name, src = sys.argv[1], sys.argv[2]
d = "/data/slates/" + name
if os.path.exists(d): sys.exit("slate " + name + " already exists; nothing changed")
if src and not os.path.isfile(src): sys.exit("source " + src + " is missing; nothing changed")
os.makedirs(d)
if src:
    s = sqlite3.connect("file:" + src + "?mode=ro", uri=True); t = sqlite3.connect(d + "/studio.db")
    s.backup(t); t.close(); s.close()' "$name" "$src"
  echo "slate $name made. Next: scripts/studio_slate.sh use $name" ;;
use)
  [ $# -eq 1 ] || usage
  name="$1"
  if [ "$name" = main ]; then
    echo "unset STUDIO_DB_PATH STUDIO_PUBLISHED_PATH"
  else
    valid "$name"
    pyx 'import os, sys; sys.exit(0 if os.path.isdir("/data/slates/" + sys.argv[1]) else 1)' "$name" || { echo "slate $name does not exist: scripts/studio_slate.sh new $name" >&2; exit 1; }
    echo "# slate $name exists. Run these in the shell that runs stack.sh (and again before every later up or recreate):" >&2
    echo "export STUDIO_DB_PATH=/data/slates/$name/studio.db"
    echo "export STUDIO_PUBLISHED_PATH=/published/slates/$name"
  fi
  echo "# then recreate all three (call-state's replay watermark and studio-assistant's spend cap live in memory):" >&2
  echo "scripts/stack.sh recreate studio studio-assistant callstate" ;;
status)
  want="${STUDIO_DB_PATH:-/data/studio.db}"
  case "$want" in /data/studio.db) sel=main ;; /data/slates/*/studio.db) sel="${want#/data/slates/}"; sel="${sel%/studio.db}" ;; *) sel="unknown ($want)" ;; esac
  got="$(podman exec "$C" printenv STUDIO_DB)" || { echo "cannot read the running studio's env" >&2; exit 1; }
  echo "shell selects: $sel ($want)"
  echo "studio runs:   $got"
  [ "$got" = "$want" ] || { echo "MISMATCH: the shell env and the running studio differ; recreate studio studio-assistant callstate" >&2; exit 1; }
  echo "match" ;;
list)
  echo main
  pyx 'import os
d = "/data/slates"
for n in sorted(os.listdir(d) if os.path.isdir(d) else []): print(n)' ;;
seed)
  echo "warning: agent bodies run paid model evals against the running studio's own slate" >&2
  if [ $# -eq 0 ]; then podman exec "$C" python -m synapse.studio.seed; exit; fi
  [ $# -eq 1 ] && [ -d "$1" ] || { echo "overlay dir '${1-}' not found" >&2; usage; }
  # one JSON {"kind": {"name": body}} from <dir>/<kind>/<name>.json, in release order
  python3 -c 'import json, pathlib, sys
root, out = pathlib.Path(sys.argv[1]), {}
for k in ("tool", "guardrail", "policy", "template", "agent", "flow", "binding"):
    if (root / k).is_dir():
        out[k] = {p.stem: json.loads(p.read_text()) for p in sorted((root / k).glob("*.json"))}
json.dump(out, sys.stdout)' "$1" | podman exec -i "$C" python -m synapse.studio.seed --stdin ;;
*) usage ;;
esac
