#!/bin/sh
# Join a demo's caller and supervisor recordings into one small MP4, caller left, supervisor right.
# The supervisor context opens later and both end together, so the supervisor side is black until it starts.
# Usage: scripts/demo_side_by_side.sh caller.webm supervisor.webm [out.mp4]   (release asset only, never committed)
set -eu
[ -f "${1:-}" ] && [ -f "${2:-}" ] || { echo "usage: $0 caller.webm supervisor.webm [out.mp4]" >&2; exit 2; }
OUT="${3:-$(dirname "$1")/demo.mp4}"
dur() { ffprobe -v error -show_entries format=duration -of csv=p=0 "$1"; }
LATE=$(echo "$(dur "$1") $(dur "$2")" | awk '{d=$1-$2; print (d>0?d:0)}')
ffmpeg -v error -y -i "$1" -i "$2" -filter_complex \
  "[0:v]fps=15,scale=800:450[a];[1:v]fps=15,scale=800:450,tpad=start_duration=${LATE}:color=black[b];[a][b]hstack=inputs=2:shortest=1[v]" \
  -map "[v]" -an -c:v libx264 -preset slow -crf 30 -pix_fmt yuv420p -movflags +faststart "$OUT"
ls -l "$OUT" | awk '{print $5, $NF}'
