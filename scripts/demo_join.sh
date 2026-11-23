#!/bin/sh
# Join a demo's caller and supervisor recordings into one MP4, full size, one after the other: the caller's story, then the supervisor's review.
# Usage: scripts/demo_join.sh caller.(webm|mp4) supervisor.webm [out.mp4]   (the one committed demo video, at most 4 MB)
# A caller file with an audio track (the output of scripts/demo_mux.sh) keeps it, then silence under the supervisor part.
# FPS (default 15), CRF (default 30) and ABR (audio bit rate, default 12k) tune the size.
set -eu
[ -f "${1:-}" ] && [ -f "${2:-}" ] || { echo "usage: $0 caller.webm supervisor.webm [out.mp4]" >&2; exit 2; }
OUT="${3:-$(dirname "$1")/lost-card-demo.mp4}"
V="[0:v]fps=${FPS:-15},scale=1280:720[a];[1:v]fps=${FPS:-15},scale=1280:720[b];[a][b]concat=n=2:v=1:a=0[v]"
if [ -n "$(ffprobe -v error -select_streams a -show_entries stream=codec_type -of csv=p=0 "$1")" ]; then
  SUPLEN="$(ffprobe -v error -show_entries format=duration -of csv=p=0 "$2")"
  ffmpeg -v error -y -i "$1" -i "$2" -f lavfi -t "$SUPLEN" -i anullsrc=r=48000:cl=mono -filter_complex \
    "$V;[0:a]aresample=48000,aformat=channel_layouts=mono[c];[c][2:a]concat=n=2:v=0:a=1[au]" \
    -map "[v]" -map "[au]" -c:v libx264 -preset slow -crf "${CRF:-30}" -pix_fmt yuv420p -c:a libopus -b:a "${ABR:-12k}" -movflags +faststart "$OUT"
else
  ffmpeg -v error -y -i "$1" -i "$2" -filter_complex "$V" \
    -map "[v]" -an -c:v libx264 -preset slow -crf "${CRF:-30}" -pix_fmt yuv420p -movflags +faststart "$OUT"
fi
ls -l "$OUT" | awk '{print $5, $NF}'
