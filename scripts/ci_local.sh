#!/bin/sh
# Runs the steps of .github/workflows/ci.yml locally in a throwaway Linux container: uv sync, the setup-doc command
# check and the smoke tier. It clones HEAD into a temp folder, binds it read-only, copies it inside the container
# and removes the container (--rm) and the clone afterwards. No named volumes; nothing else is mounted or touched.
# The workflow targets macos-15, so a pass here is Linux evidence; macOS-only and needs_models tests run on the host.
# Usage: scripts/ci_local.sh    Exit code is the container's: 0 when every step passed.
set -eu
ROOT="$(cd "$(dirname "$0")/.." && pwd -P)"
# the app image's base (deploy/manifest.toml), so no new pull; uv is pinned below as in pyproject.toml
IMAGE="${CI_LOCAL_IMAGE:-docker.io/library/python:3.14-slim-trixie@sha256:9aaa474097d094040649f2162a627c0049b408f52138d980916788d80f04802f}"
T="$(mktemp -d "${TMPDIR:-/tmp}/synapse-ci-local.XXXXXX")"
trap 'rm -rf "$T"' EXIT
git clone -q --no-hardlinks "$ROOT" "$T/src"
podman run --rm -v "$T/src:/src:ro" -e UV_PYTHON_DOWNLOADS=never "$IMAGE" sh -euc '
  apt-get update -qq && apt-get install -y -qq git >/dev/null  # check_docs_commands.sh clones
  pip install -q --root-user-action=ignore uv==0.13.5
  cp -a /src /work && useradd -m ci && chown -R ci /work
  # not root: the unreadable-file tests rely on file modes, which root ignores
  su ci -s /bin/sh -c "set -eu; cd /work; export UV_PYTHON_DOWNLOADS=never
    uv sync --locked --group pki --group langgraph
    echo \"== setup docs name only commands that exist\"; scripts/check_docs_commands.sh
    echo \"== smoke tier (no model files)\"
    scripts/test_fast.sh -m \"not claude and not network and not timing and not slow and not needs_models\""
'
