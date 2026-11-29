#!/bin/sh
# Commit approved demo takes (results/review/approved.json), and push only with --push after a y/N prompt.
#   scripts/demos_commit.sh <slug...> | --all-approved  [--dry-run] [--yes] [--push]
#   scripts/demos_commit.sh --push [--dry-run] [--yes]
# Details: demos/player/README.md, "Review and commit".
exec node "$(dirname "$0")/../demos/player/review/commit.ts" "$@"
