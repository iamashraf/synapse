#!/bin/sh
# Build the three Synapse images. Bases are pinned by digest in the Dockerfiles; see deploy/manifest.toml.
# LiveKit builds from the sibling livekit-moq repo, with moqtransport (its go.mod replace target) as an extra context.
set -eu
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
G="${G:-$HOME/github_space}"

command podman build -t synapse-app -f "$ROOT/deploy/synapse.Dockerfile" "$ROOT"
command podman build -t synapse-tts -f "$ROOT/deploy/tts/Dockerfile" "$ROOT"
command podman build -t synapse-livekit -f "$ROOT/deploy/livekit.Dockerfile" \
  --build-context moqtransport="$G/moqtransport" "$G/livekit-moq"
