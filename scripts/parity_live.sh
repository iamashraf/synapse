#!/bin/sh
# Engine parity run (5 scripted calls per engine); see e2e/README.md "Engine parity run". Usage: scripts/parity_live.sh --engine direct|langgraph [--live] | --report a.json b.json
set -eu
cd "$(dirname "$0")/../e2e"
exec node parity-live.mjs "$@"
