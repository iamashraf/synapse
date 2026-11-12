#!/bin/sh
# Scan the base and built images for HIGH and CRITICAL findings. One report per image in results/stack/scans/. Never fails on findings.
set -u
ROOT=$(cd "$(dirname "$0")/.." && pwd)
OUT="$ROOT/results/stack/scans"
TRIVY="docker.io/aquasec/trivy@sha256:fc223b6f033406fd0c5efe59b566295e90cff76ccd2af696bd0d66d53ad83a2d"
mkdir -p "$OUT"
TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT

trivy() { command podman run --rm -v trivy-cache:/root/.cache/ "$@"; }

for name in python golang alpine; do
  ref=$(sed -n "/^name = \"$name\"\$/{n;s/^ref = \"\(.*\)\"\$/\1/p;}" "$ROOT/deploy/manifest.toml")
  [ -n "$ref" ] || { echo "no manifest ref for $name" >&2; continue; }
  trivy "$TRIVY" image --severity HIGH,CRITICAL --quiet "$ref" > "$OUT/$name.txt" 2>&1
  echo "scanned $name"
done

for img in synapse-app synapse-tts synapse-livekit; do
  command podman save -o "$TMP/$img.tar" "localhost/$img:latest" || { echo "save failed: $img" >&2; continue; }
  trivy -v "$TMP:/in:ro" "$TRIVY" image --severity HIGH,CRITICAL --quiet --input "/in/$img.tar" > "$OUT/$img.txt" 2>&1
  echo "scanned $img"
done
exit 0
