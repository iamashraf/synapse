#!/usr/bin/env bash
# One call's story on the live stack, from the ring or first chat message to the post-call records, and its gaps.
#   scripts/call_story.sh CALL_ID [--json]
# Read-only: the worker's rows come from the console container (it holds the worker's audit trail), the rest from
# call-state's own files. Exit 1 when a stage is missing.
set -euo pipefail
[[ $# -ge 1 ]] || { echo "usage: $0 CALL_ID [--json]" >&2; exit 2; }
PROJECT=${COMPOSE_PROJECT:-synapse}
podman exec "${PROJECT}-console-1" python -m synapse.callstate.story "$1" --dump-worker \
  | podman exec -i "${PROJECT}-callstate-1" python -m synapse.callstate.story "$@" --worker-audit -
