#!/bin/sh
# Scan the base and built images for HIGH and CRITICAL findings. One report per image in results/stack/scans/.
# Findings never fail the script; a scan that could not run does (exit 1, naming the image), so "scanned" is real evidence.
set -u
ROOT=$(cd "$(dirname "$0")/.." && pwd)
OUT="${SCAN_OUT:-$ROOT/results/stack/scans}"
TRIVY="docker.io/aquasec/trivy@sha256:fc223b6f033406fd0c5efe59b566295e90cff76ccd2af696bd0d66d53ad83a2d"
mkdir -p "$OUT"
TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT
failed=""

trivy() { command podman run --rm -v trivy-cache:/root/.cache/ "$@"; }

fail() { echo "SCAN FAILED: $1: $2" >&2; failed="$failed $1"; }

for name in python livekit golang alpine langfuse-web langfuse-worker langfuse-clickhouse langfuse-minio langfuse-redis langfuse-postgres; do
  ref=$(sed -n "/^name = \"$name\"\$/{n;s/^ref = \"\(.*\)\"\$/\1/p;}" "$ROOT/deploy/manifest.toml")
  [ -n "$ref" ] || { fail "$name" "no manifest ref"; continue; }
  if trivy "$TRIVY" image --severity HIGH,CRITICAL --quiet "$ref" > "$OUT/$name.txt" 2>&1; then echo "scanned $name"
  else fail "$name" "trivy did not finish, see $OUT/$name.txt"; fi
done

for img in synapse-app synapse-tts synapse-livekit; do
  [ "$img" != synapse-livekit ] || command podman image exists "localhost/$img:latest" || continue  # the QUIC fork build (STACK_QUIC=1) only
  command podman save -o "$TMP/$img.tar" "localhost/$img:latest" || { fail "$img" "podman save failed"; continue; }
  if trivy -v "$TMP:/in:ro" "$TRIVY" image --severity HIGH,CRITICAL --quiet --input "/in/$img.tar" > "$OUT/$img.txt" 2>&1; then echo "scanned $img"
  else fail "$img" "trivy did not finish, see $OUT/$img.txt"; fi
done
[ -z "$failed" ] || { echo "scan incomplete, no evidence for:$failed" >&2; exit 1; }
