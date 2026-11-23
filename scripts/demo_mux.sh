#!/bin/sh
# Mux a demo screen recording with its call audio into a small H.264 + Opus MP4 (release asset only, never committed).
# Usage: scripts/demo_mux.sh caller.webm call-audio.webm out.mp4 [--meta call-audio.json --mute-tag id] [--mute A-B] [--dry-run]
# Finds the black sync marker in the video for -itsoffset, trims it, and can mute ranges (the spoken customer id). Details: e2e/demo/mux.mjs.
exec node "$(dirname "$0")/../e2e/demo/mux.mjs" "$@"
