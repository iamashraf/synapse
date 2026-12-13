#!/bin/sh
# Build the Synapse images (`build_images.sh app` builds synapse-app only, for stack.sh up). Bases are pinned by digest in the Dockerfiles; see deploy/manifest.toml.
# The default stack runs stock LiveKit (pulled by scripts/setup.sh), so only synapse-app and synapse-tts are built.
# STACK_QUIC=1 (set, or remembered by stack.sh) also builds synapse-livekit, the QUIC fork (docs/ref-quic-mode.md): from $LIVEKIT_SRC (default: $G/livekit-quic,
# G defaulting to vendor/ in the repo, which scripts/fetch_forks.sh clones at the commit in deploy/manifest.toml), with deploy/livekit-quic.patch applied
# to a temporary copy (the checkout is never modified) and moqtransport (its go.mod replace target) as an extra context.
# The console and customer web bundles are built inside the image (the web stage of deploy/synapse.Dockerfile: npm ci from the lockfile, then
# npm run build and build:customer), so a stale git-ignored dist can never be baked in. Check the image holds a fresh build:
#   podman run --rm --entrypoint grep synapse-app -o 'index-[A-Za-z0-9_-]*\.js' synapse/console/web/dist/index.html   # equals: (cd synapse/console/web && npm ci && npm run build) && grep -o 'index-[A-Za-z0-9_-]*\.js' dist/index.html
set -eu
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
G="${G:-$ROOT/vendor}"
src="${LIVEKIT_SRC:-}"
[ -n "$src" ] || src="$G/livekit-quic"
# as stack.sh: the shell's STACK_QUIC, else the remembered choice, so a QUIC stack's fork image is not left stale
quic="${STACK_QUIC:-$(cat "$ROOT/results/stack/choice.STACK_QUIC" 2>/dev/null || echo 0)}"
# org.opencontainers.image.revision/source labels, set with --label (a build-arg value does not key buildah's cached LABEL layer, so it went stale): the checkout's HEAD and origin URL (unknown when it has no origin)
meta() { printf -- '--label org.opencontainers.image.revision=%s --label org.opencontainers.image.source=%s' "$(git -C "$1" rev-parse HEAD 2>/dev/null || echo unknown)" "$(git -C "$1" remote get-url origin 2>/dev/null | sed 's|//[^/@]*@|//|' | grep . || echo unknown)"; }
# the app build uses the context's .containerignore (no models/); tts and livekit pass their own allowlists with --ignorefile (this podman ignores a
# per-Containerfile name such as deploy/livekit.Dockerfile.containerignore)
# shellcheck disable=SC2046
app() { command podman build $(meta "$ROOT") $([ "${STACK_DEMO:-0}" = 1 ] && echo --build-arg VITE_DEMO_PHONE=1) --label synapse.src="$("$ROOT/scripts/app_src_id.sh" "$ROOT")" -t synapse-app -f "$ROOT/deploy/synapse.Dockerfile" "$ROOT"; }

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

# The two Kokoro files the tts image ships go in as their own build context: models/ may be a symlink out of the checkout, which podman does not
# follow inside a context. cp follows it; the staged copies are checked against their manifest SHA-256 before any podman step.
kokoro="$(mktemp -d)"
trap 'rm -rf "$kokoro"' EXIT
for f in kokoro-v1.0.onnx voices-v1.0.bin; do
  [ -f "$ROOT/models/$f" ] || { echo "$ROOT/models/$f is missing: run scripts/fetch_models.py; nothing built" >&2; exit 1; }
  cp "$ROOT/models/$f" "$kokoro/"
done
"$ROOT/.venv/bin/python" -c 'import sys; sys.path.insert(0, sys.argv[1]); from scripts.verify_manifest import check, load
es = [e for e in load()["file"] if e["name"] in sys.argv[3:]]
errs = [x for x in (check({**e, "path": sys.argv[2] + "/" + e["name"]}) for e in es) if x] + [f"no manifest entry: {n}" for n in set(sys.argv[3:]) - {e["name"] for e in es}]
errs and sys.exit("\n".join(errs) + "\nmodels/ does not match deploy/manifest.toml: run scripts/fetch_models.py; nothing built")' "$ROOT" "$kokoro" kokoro-v1.0.onnx voices-v1.0.bin

app
# shellcheck disable=SC2046
command podman build $(meta "$ROOT") --ignorefile "$ROOT/deploy/tts/Dockerfile.containerignore" --build-context kokoro="$kokoro" -t synapse-tts -f "$ROOT/deploy/tts/Dockerfile" "$ROOT"
rm -rf "$kokoro"
trap - EXIT
[ "$quic" = 1 ] || exit 0
[ -d "$src" ] || { echo "STACK_QUIC=1: no LiveKit fork at $src; run scripts/fetch_forks.sh (docs/ref-quic-mode.md)" >&2; exit 1; }
echo "LiveKit source: $src at $(git -C "$src" rev-parse --short HEAD)"
# the patch goes onto a copy without .git; a tree that already carries it (a LIVEKIT_SRC override) is built as it is
build_src="$src"
if ! git -C "$src" apply --check -R "$ROOT/deploy/livekit-quic.patch" 2>/dev/null; then
  build_src="$(mktemp -d)"
  trap 'rm -rf "$build_src"' EXIT
  tar -C "$src" --exclude=.git -cf - . | tar -C "$build_src" -xf -
  git -C "$build_src" apply "$ROOT/deploy/livekit-quic.patch"
fi
# shellcheck disable=SC2046
command podman build $(meta "$src") --ignorefile "$ROOT/deploy/livekit.Dockerfile.containerignore" --build-arg "SECURITY_REFRESH=$(date +%Y%m%d)" -t synapse-livekit -f "$ROOT/deploy/livekit.Dockerfile" \
  --build-context moqtransport="${MOQ_SRC:-$G/moqtransport-quic}" "$build_src"
