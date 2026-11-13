#!/bin/sh
# Build the three Synapse images. Bases are pinned by digest in the Dockerfiles; see deploy/manifest.toml.
# LiveKit builds from the sibling livekit-moq repo, with moqtransport (its go.mod replace target) as an extra context.
set -eu
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
G="${G:-$HOME/github_space}"

# The images install deploy/requirements.lock and deploy/tts/requirements.lock with pip --require-hashes (no uv in any
# image). Both are exports of their uv.lock; refuse to build from a stale or hand-edited one.
check_export() {
  (cd "$1" && UV_PYTHON_DOWNLOADS=never uv export --locked --no-dev --no-emit-project --format requirements-txt) \
    | cmp -s - "$2" || { echo "$2 is not a fresh export of $1/uv.lock; see deploy/manifest.toml" >&2; exit 1; }
}
check_export "$ROOT" "$ROOT/deploy/requirements.lock"
check_export "$ROOT/deploy/tts" "$ROOT/deploy/tts/requirements.lock"

command podman build -t synapse-app -f "$ROOT/deploy/synapse.Dockerfile" "$ROOT"
command podman build -t synapse-tts -f "$ROOT/deploy/tts/Dockerfile" "$ROOT"
command podman build -t synapse-livekit -f "$ROOT/deploy/livekit.Dockerfile" \
  --build-context moqtransport="$G/moqtransport" "$G/livekit-moq"
