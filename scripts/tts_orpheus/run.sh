#!/bin/sh
# Orpheus narration for one demo: run.sh <demo-id> [out dir]. Called by scripts/demo_narration.sh when NARRATOR_ENGINE=orpheus.
# Refuses while a Playwright run is active (about 9 GB peak) or another Orpheus run holds the lock. Offline: models come from setup.sh.
# env: NARRATOR_VOICE (default tara), NARRATOR_SPEED (tempo factor, default 1.05), ASR_MIN (0.85), ASR_REROLLS (2), TTS_LAB.
set -eu
HERE="$(cd "$(dirname "$0")" && pwd)"; REPO="$(cd "$HERE/../.." && pwd)"
LAB="${TTS_LAB:-$HOME/synapse-run/tts-lab}"; PY="$LAB/orpheus-venv/bin/python"
[ -x "$PY" ] || { echo "orpheus not set up: run scripts/tts_orpheus/setup.sh" >&2; exit 2; }
pgrep -f "playwright test" > /dev/null && { echo "a Playwright run is active: not starting Orpheus (memory)" >&2; exit 3; }
LOCK="$LAB/orpheus.lock"
if ! mkdir "$LOCK" 2> /dev/null; then
  kill -0 "$(cat "$LOCK/pid" 2> /dev/null)" 2> /dev/null && { echo "another Orpheus run holds $LOCK" >&2; exit 3; }
  rm -rf "$LOCK"; mkdir "$LOCK"
fi
echo $$ > "$LOCK/pid"; trap 'rm -rf "$LOCK"' EXIT INT TERM
D="${2:?out dir}"; mkdir -p "$D"
HF_HUB_OFFLINE=1 "$PY" "$HERE/gen.py" "$REPO/demos/$1/narration.json" "$D"
