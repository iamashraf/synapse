#!/bin/sh
# Build the three Synapse images (`build_images.sh app` builds synapse-app only, for stack.sh up). Bases are pinned by digest in the Dockerfiles; see deploy/manifest.toml.
# LiveKit builds from $LIVEKIT_SRC (default: the sibling livekit-moq-synapse worktree if present, else livekit-moq),
# with moqtransport (its go.mod replace target) as an extra context.
# The console and customer web bundles are built inside the image (the web stage of deploy/synapse.Dockerfile: npm ci from the lockfile, then
# npm run build and build:customer), so a stale git-ignored dist can never be baked in. Check the image holds a fresh build:
#   podman run --rm --entrypoint grep synapse-app -o 'index-[A-Za-z0-9_-]*\.js' synapse/console/web/dist/index.html   # equals: (cd synapse/console/web && npm ci && npm run build) && grep -o 'index-[A-Za-z0-9_-]*\.js' dist/index.html
set -eu
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
G="${G:-$HOME/github_space}"
src="${LIVEKIT_SRC:-}"
if [ -z "$src" ]; then
  if [ -d "$G/livekit-moq-synapse" ]; then src="$G/livekit-moq-synapse"; else src="$G/livekit-moq"; fi
fi
# org.opencontainers.image.revision/source labels, set with --label (a build-arg value does not key buildah's cached LABEL layer, so it went stale): the checkout's HEAD and origin URL (unknown when it has no origin)
meta() { printf -- '--label org.opencontainers.image.revision=%s --label org.opencontainers.image.source=%s' "$(git -C "$1" rev-parse HEAD 2>/dev/null || echo unknown)" "$(git -C "$1" remote get-url origin 2>/dev/null || echo unknown)"; }
# the app build uses the context's .containerignore (no models/); tts and livekit pass their own allowlists with --ignorefile (this podman ignores a
# per-Containerfile name such as deploy/livekit.Dockerfile.containerignore)
# shellcheck disable=SC2046
app() { command podman build $(meta "$ROOT") $([ "${STACK_DEMO:-0}" = 1 ] && echo --build-arg VITE_DEMO_PHONE=1) --label synapse.src="$("$ROOT/scripts/app_src_id.sh" "$ROOT")" -t synapse-app -f "$ROOT/deploy/synapse.Dockerfile" "$ROOT"; }
echo "LiveKit source: $src at $(git -C "$src" rev-parse --short HEAD)"

# The images install deploy/requirements.lock (+ requirements-langgraph.lock) and deploy/tts/requirements.lock with pip --require-hashes (no uv in any
# image). Both are exports of their uv.lock; refuse to build from a stale or hand-edited one.
check_export() {
  (cd "$1" && UV_PYTHON_DOWNLOADS=never uv export --locked --no-dev --no-emit-project --format requirements-txt) \
    | cmp -s - "$2" || { echo "$2 is not a fresh export of $1/uv.lock; see deploy/manifest.toml" >&2; exit 1; }
}
check_export "$ROOT" "$ROOT/deploy/requirements.lock"
(cd "$ROOT" && UV_PYTHON_DOWNLOADS=never uv export --locked --only-group langgraph --no-emit-project --format requirements-txt) \
  | cmp -s - "$ROOT/deploy/requirements-langgraph.lock" || { echo "deploy/requirements-langgraph.lock is not a fresh export of uv.lock" >&2; exit 1; }
if [ "${1:-}" = app ]; then app; exit; fi
check_export "$ROOT/deploy/tts" "$ROOT/deploy/tts/requirements.lock"

app
# shellcheck disable=SC2046
command podman build $(meta "$ROOT") --ignorefile "$ROOT/deploy/tts/Dockerfile.containerignore" -t synapse-tts -f "$ROOT/deploy/tts/Dockerfile" "$ROOT"
# shellcheck disable=SC2046
command podman build $(meta "$src") --ignorefile "$ROOT/deploy/livekit.Dockerfile.containerignore" -t synapse-livekit -f "$ROOT/deploy/livekit.Dockerfile" \
  --build-context moqtransport="$G/moqtransport" "$src"
