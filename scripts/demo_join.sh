#!/bin/sh
# Join a demo's caller and supervisor recordings into one MP4, full size, one after the other: the caller's story, then the supervisor's review.
# Usage: scripts/demo_join.sh caller.webm supervisor.webm [out.mp4]   (the one committed demo video, at most 1 MB)
set -eu
[ -f "${1:-}" ] && [ -f "${2:-}" ] || { echo "usage: $0 caller.webm supervisor.webm [out.mp4]" >&2; exit 2; }
OUT="${3:-$(dirname "$1")/lost-card-demo.mp4}"
ffmpeg -v error -y -i "$1" -i "$2" -filter_complex \
  "[0:v]fps=15,scale=1280:720[a];[1:v]fps=15,scale=1280:720[b];[a][b]concat=n=2:v=1:a=0[v]" \
  -map "[v]" -an -c:v libx264 -preset slow -crf 30 -pix_fmt yuv420p -movflags +faststart "$OUT"
ls -l "$OUT" | awk '{print $5, $NF}'
