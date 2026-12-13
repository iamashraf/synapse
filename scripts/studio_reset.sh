#!/bin/sh
# Reset the studio in place to a known starting state: base seed agents, plus one demo's overlay (seed/slates/<demo>/).
# Usage: scripts/studio_reset.sh <demo|base> [--yes] [--seed-only]      base = base seed only
# --seed-only skips the stop, wipe and start: it runs the one seed again against the running studio, to resume after a failed
# eval. Objects already live or passed are skipped; only the failed agents are evaluated again.
# SEED_WORKERS=1 seeds serially (debugging); STUDIO_EVAL_WORKERS (studio-assistant env, default 4) sets how many evals run at once.
# Without --yes it prints what it would delete and do, exits 3 and changes nothing (never prompts).
# Steps: stop callstate, studio-assistant, studio; delete the studio DB files, seed request/result and the CHILDREN of /published
# (never the folders or volumes); start studio and studio-assistant; wait for studio healthy; ONE seed request of the base seed,
# seed/sample-bank/mcp-apps (the MCP sample set, every run) and the demo overlay, so the model evals of all agents overlap; start callstate LAST.
# A fresh callstate process has an empty replay watermark, so it accepts the studio's fresh bundle (the studio writes KILL seq 0,
# bundle-000000 and CURRENT itself): no kill record or sequence bump is needed.
# Never runs rm, volume, prune, down or compose. Volume names are fixed here, never read from the environment.
# The overlay goes through the studio's own service request (seed --stdin), not HTTP routes, so the 30 non-GET/minute route limit
# does not apply. Keep it that way. The base seed and the overlay agents run paid model evals and can take many minutes.
set -eu
ROOT="$(cd "$(dirname "$0")/.." && pwd -P)"
IMG="localhost/synapse-app:latest"
STUDIO=synapse-studio-1
ASSIST=synapse-studio-assistant-1
CALLSTATE=synapse-callstate-1
FILES="studio.db studio.db-wal studio.db-shm studio.db-journal seed.request seed.result"
usage() { echo "usage: scripts/studio_reset.sh <demo|base> [--yes] [--seed-only]" >&2; exit 2; }
[ $# -ge 1 ] && [ $# -le 3 ] || usage
DEMO="$1"
shift
YES=0
SEED_ONLY=0
for a in "$@"; do
  case "$a" in --yes) YES=1 ;; --seed-only) SEED_ONLY=1 ;; *) usage ;; esac
done
case "$DEMO" in
  [a-z]*) case "$DEMO" in *[!a-z0-9_-]*) usage ;; esac; [ "${#DEMO}" -le 41 ] || usage ;;
  *) usage ;;
esac
BASE_SET="$ROOT/seed/sample-bank/mcp-apps"
[ -d "$BASE_SET" ] || { echo "no folder seed/sample-bank/mcp-apps (nothing was touched)" >&2; exit 2; }
OVERLAY=""
if [ "$DEMO" != base ]; then
  OVERLAY="$ROOT/seed/slates/$DEMO"
  [ -d "$OVERLAY" ] || { echo "no overlay folder seed/slates/$DEMO (nothing was touched)" >&2; exit 2; }
fi

if [ "$YES" -ne 1 ]; then
  echo "studio_reset $DEMO would (rerun with --yes):"
  if [ "$SEED_ONLY" -eq 1 ]; then
    echo "  --seed-only: no stop, wipe or start; steps 1 to 3 are skipped"
  fi
  echo "  1. podman stop $CALLSTATE $ASSIST $STUDIO"
  for f in $FILES; do echo "  2. delete /data/$f (volume synapse_studio-data)"; done
  echo "  2. delete every child of /published (volume synapse_studio-published; the folder stays)"
  echo "     refuses, deleting nothing, if /data holds any other entry"
  echo "  3. podman start $STUDIO $ASSIST, wait up to 120 s for studio healthy"
  echo "  4. ONE seed --stdin request: the base seed, seed/sample-bank/mcp-apps (MCP sample set: crm_*, delivery_*, mcp_demo*)"
  if [ -n "$OVERLAY" ]; then echo "     and the overlay seed/slates/$DEMO (paid evals; they run side by side, STUDIO_EVAL_WORKERS at a time)"; fi
  echo "  6. podman start $CALLSTATE (last)"
  echo "notes:"
  echo "  - callstate is stopped first and restarted last so its in-memory replay watermark resets; a fresh bundle seq 0 would otherwise read as pointer_stale"
  echo "  - queue 'general' and presence live in the callstate DB and survive; after the reset open the Desk and set an agent Ready (heartbeat under 45 s) or calls say nobody can answer"
  echo "  - the MCP sample server survives; it needs STACK_MTLS=1 STACK_MCP=1"
  exit 3
fi

# Runs in the throwaway container as user app. Checks everything first, then deletes; prints each deleted path.
WIPE='import os, shutil, sys
D, P = "/data", "/published"
FILES = sys.argv[1:]
for r in (D, P):
    if os.path.islink(r) or not os.path.isdir(r) or os.path.realpath(r) != r:
        sys.exit("refused: " + r + " is a symlink or not a folder")
extra = sorted(set(os.listdir(D)) - set(FILES))
if extra:
    sys.exit("refused: /data holds other entries: " + ", ".join(extra))
todo = [os.path.join(D, f) for f in FILES if os.path.lexists(os.path.join(D, f))]
todo += [os.path.join(P, c) for c in sorted(os.listdir(P))]
for p in todo:
    if os.path.islink(p) or os.path.dirname(os.path.realpath(p)) not in (D, P):
        sys.exit("refused: " + p + " is a symlink or outside /data and /published")
for p in todo:
    shutil.rmtree(p) if os.path.isdir(p) else os.unlink(p)
    print("deleted " + p)'

step=""
trap 'rc=$?; [ "$rc" -eq 0 ] || echo "studio_reset FAILED at: ${step:-start}. Rerunning is safe; add --seed-only to resume only the seed. $CALLSTATE is $([ "$SEED_ONLY" -eq 1 ] && echo untouched || echo left stopped)." >&2' EXIT

if [ "$SEED_ONLY" -eq 0 ]; then
step="1 stop"
for c in $CALLSTATE $ASSIST $STUDIO; do command podman stop "$c" </dev/null >/dev/null 2>&1 || echo "stop $c: not running, continuing"; done

step="2 wipe"
# shellcheck disable=SC2086
command podman run --rm --network none --read-only --tmpfs /tmp --user app \
  -v synapse_studio-data:/data -v synapse_studio-published:/published \
  "$IMG" python -I -c "$WIPE" $FILES </dev/null

step="3 start studio and studio-assistant"
command podman start "$STUDIO" "$ASSIST" </dev/null >/dev/null
n=0
until command podman healthcheck run "$STUDIO" </dev/null >/dev/null 2>&1; do
  n=$((n + 1))
  [ "$n" -le 60 ] || { echo "studio not healthy after 120 s" >&2; exit 1; }
  sleep 2
done
fi


# A folder <kind>/<name>.json becomes {kind: {name: body}}; <name>.draft.json goes under "drafts": {kind: {name: body}}.
# The folders are merged into one payload; the same kind and name in two folders is refused, nothing is sent.
ASSEMBLE='import json, os, sys
out = {}
for root in sys.argv[1:]:
    for kind in ("tool", "guardrail", "policy", "template", "agent", "flow", "binding"):
        d = os.path.join(root, kind)
        if not os.path.isdir(d):
            continue
        for f in sorted(os.listdir(d)):
            if f.endswith(".draft.json"):
                dest, name = out.setdefault("drafts", {}).setdefault(kind, {}), f[:-11]
            elif f.endswith(".json"):
                dest, name = out.setdefault(kind, {}), f[:-5]
            else:
                continue
            if name in dest:
                sys.exit("refused: " + kind + "/" + name + " is in two seed folders")
            with open(os.path.join(d, f)) as fh:
                dest[name] = json.load(fh)
print(json.dumps(out))'
step="4 seed"
JSON="$(python3 -c "$ASSEMBLE" "$ROOT/seed/sample-bank/studio" "$BASE_SET" ${OVERLAY:+"$OVERLAY"})"
printf '%s' "$JSON" | command podman exec -i ${SEED_WORKERS:+-e "SEED_WORKERS=$SEED_WORKERS"} "$STUDIO" python -m synapse.studio.seed --stdin

step="6 start callstate"
command podman start "$CALLSTATE" </dev/null >/dev/null
step=""
echo "studio_reset $DEMO done: studio reset and seeded, $CALLSTATE started last"
