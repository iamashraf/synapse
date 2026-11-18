#!/bin/sh
# Owner shell commands for the agent studio.
#   scripts/studio.sh cosign <kind> <name> <version> <sha>   second factor for an R1 change when no second approver exists
# Needs STUDIO_URL (the studio internal base URL) and the owner-cli client certificate folder under the pki live directory.
set -eu
ROOT="$(cd "$(dirname "$0")/.." && pwd -P)"
case "${1:-}" in
  cosign) shift; cd "$ROOT" && exec "$ROOT/.venv/bin/python" -m synapse.studio.cosign "$@" ;;
  *) echo "usage: studio.sh cosign <kind> <name> <version> <sha>" >&2; exit 2 ;;
esac
