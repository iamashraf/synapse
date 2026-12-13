#!/bin/sh
# One-time setup for a fresh clone; safe to run again. Creates the two locked uv environments (.venv for Synapse and
# its tests, .venv-stt for Whisper), fetches and verifies model files, installs the e2e suite, pulls the pinned images and builds ours.
# STACK_QUIC=1 also fetches the three forks and builds the QUIC LiveKit image (docs/ref-quic-mode.md).
# Then start the stack with scripts/stack.sh up.
set -eu
ROOT="$(cd "$(dirname "$0")/.." && pwd -P)"
cd "$ROOT"
# use an installed Python 3.14; never download an interpreter
export UV_PYTHON_DOWNLOADS=never

for tool in uv podman node npm; do
  command -v "$tool" >/dev/null 2>&1 || { echo "$tool not found; install it first" >&2; exit 1; }
done
# the pyproject files pin uv (required-version); the stt build-dependency hash check depends on that version
want="$(sed -n 's/^required-version = "==\(.*\)"$/\1/p' "$ROOT/pyproject.toml")"
have="$(uv --version | cut -d' ' -f2)"
[ -n "$want" ] && [ "$have" = "$want" ] || { echo "uv $want is required (found uv ${have:-unknown}); install that version" >&2; exit 1; }

echo "== .venv (Synapse, from uv.lock)"
uv sync --locked --group pki --group langgraph
echo "== .venv-stt (Whisper, from deploy/stt/uv.lock)"
UV_PROJECT_ENVIRONMENT="$ROOT/.venv-stt" uv sync --locked --project "$ROOT/deploy/stt"

echo "== model files"
"$ROOT/.venv/bin/python" "$ROOT/scripts/fetch_models.py"
"$ROOT/.venv/bin/python" "$ROOT/scripts/verify_manifest.py" approved
"$ROOT/.venv/bin/python" "$ROOT/scripts/verify_manifest.py" files --strict

# STACK_TTS_MLX=1 only: the spaCy model misaki loads (it would download it on first use, which fails offline). The wheel is an optional
# manifest entry, hash-checked by the line above whenever the file is present; nothing is installed without it. `uv sync` above removes
# it again, so this step stays after the sync.
wheel="$ROOT/models/en_core_web_sm-3.8.0-py3-none-any.whl"
if [ -f "$wheel" ]; then
  echo "== en_core_web_sm into .venv-stt (hash verified above)"
  uv pip install --python "$ROOT/.venv-stt/bin/python" --no-deps --offline "$wheel"
fi

echo "== e2e (npm, from e2e/package-lock.json, no install scripts)"
(cd "$ROOT/e2e" && npm ci --ignore-scripts)

echo "== LiveKit and Langfuse images (pinned by digest in deploy/compose.yaml)"
# Two of them come from cgr.dev/chainguard. The Podman VM's image policy refuses any registry it does not list. This only checks;
# it never edits the VM's policy.
if ! command podman machine ssh 'grep -q "\"cgr.dev/chainguard\"" ~/.config/containers/policy.json' >/dev/null 2>&1; then
  cat >&2 <<'MSG'
The Podman VM's image policy has no cgr.dev/chainguard scope, so two Langfuse images cannot be pulled.
Add this entry under "transports" > "docker" in ~/.config/containers/policy.json inside the VM
(podman machine ssh), next to "docker.io", then run this script again:

            "cgr.dev/chainguard": [
                {
                    "type": "insecureAcceptAnything"
                }
            ]
MSG
  exit 1
fi
# not an image the owner has not approved yet (verify_manifest.py HELD): `stack.sh otel` needs those, after the approval
for ref in $("$ROOT/.venv/bin/python" "$ROOT/scripts/verify_manifest.py" refs "$ROOT/deploy/compose.yaml"); do
  command podman pull "$ref"
done

# QUIC mode only (docs/ref-quic-mode.md): the default stack runs stock LiveKit and the npm livekit-client, no forks
if [ "${STACK_QUIC:-0}" = 1 ]; then
  echo "== fork checkouts (pinned in deploy/manifest.toml; the QUIC call transport builds from them)"
  "$ROOT/scripts/fetch_forks.sh"
fi

echo "== images"
"$ROOT/scripts/build_images.sh"

echo "setup done; start the stack with scripts/stack.sh up"
