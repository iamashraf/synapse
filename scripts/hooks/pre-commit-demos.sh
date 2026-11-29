#!/bin/sh
# Optional pre-commit hook: blocks a staged demos/*/*-demo.mp4 that is not the approved take
# (sha256 in results/review/approved.json). Not installed automatically. Install from the repo root:
#   ln -sf "$PWD/scripts/hooks/pre-commit-demos.sh" "$(git rev-parse --git-path hooks)/pre-commit"
exec node "$(git rev-parse --show-toplevel)/demos/player/review/hook.ts"
