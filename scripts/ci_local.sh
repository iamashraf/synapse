#!/bin/sh
# Runs the steps of .github/workflows/ci.yml locally in a throwaway Linux container: uv sync, the setup-doc command
# check and the smoke tier. It clones HEAD into a temp folder, binds it read-only, copies it inside the container
# and removes the container (--rm) and the clone afterwards. No named volumes; nothing else is mounted or touched.
# The workflow targets macos-15, so a pass here is Linux evidence; macOS-only and needs_models tests run on the host.
# Usage: scripts/ci_local.sh    Exit code is the container's: 0 when every step passed.
set -eu
ROOT="$(cd "$(dirname "$0")/.." && pwd -P)"
IMAGE="${CI_LOCAL_IMAGE:-ghcr.io/astral-sh/uv:0.13.5-python3.14-bookworm}"  # uv pinned as in pyproject.toml
T="$(mktemp -d "${TMPDIR:-/tmp}/synapse-ci-local.XXXXXX")"
trap 'rm -rf "$T"' EXIT
git clone -q --no-hardlinks "$ROOT" "$T/src"
podman run --rm -v "$T/src:/src:ro" -e UV_PYTHON_DOWNLOADS=never "$IMAGE" sh -euc '
  cp -a /src /work && cd /work
  uv sync --locked --group pki --group langgraph
  echo "== setup docs name only commands that exist"; scripts/check_docs_commands.sh
  echo "== smoke tier (no model files)"
  scripts/test_fast.sh -m "not claude and not network and not timing and not slow and not needs_models"
'
