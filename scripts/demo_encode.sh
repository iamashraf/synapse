#!/bin/sh
# Re-encode a recorded demo .webm to a small H.264 MP4 (release asset only, never committed).
# Usage: scripts/demo_encode.sh in.webm [out.mp4] [audio.wav]   no audio unless a third argument is given
set -eu
[ -f "${1:-}" ] || { echo "usage: $0 in.webm [out.mp4] [audio-file]" >&2; exit 2; }
IN="$1"; OUT="${2:-${IN%.*}.mp4}"; AUDIO="${3:-}"
set -- -y -i "$IN"
if [ -n "$AUDIO" ]; then set -- "$@" -i "$AUDIO" -map 0:v -map 1:a -c:a aac -b:a 64k -shortest; else set -- "$@" -an; fi
# scale only shrinks: min(iw,1280) wide, even height
ffmpeg -v error -stats "$@" -vf "fps=15,scale='min(1280,iw)':-2" -c:v libx264 -preset slow -crf 30 \
  -pix_fmt yuv420p -movflags +faststart "$OUT"
ls -l "$OUT" | awk '{print $5, $NF}'
