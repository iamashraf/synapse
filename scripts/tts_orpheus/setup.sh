#!/bin/sh
# One-time setup for the Orpheus narrator: venv OUTSIDE the repo plus the model downloads (the only network use; no HF token, public repos).
# Models: mlx-community/orpheus-3b-0.1-ft-bf16 (about 6 GB), mlx-community/snac_24khz, mlx-community/whisper-small-mlx. Run once; narration runs offline after.
set -eu
LAB="${TTS_LAB:-$HOME/synapse-run/tts-lab}"; V="$LAB/orpheus-venv"; HERE="$(cd "$(dirname "$0")" && pwd)"
mkdir -p "$LAB"
[ -x "$V/bin/python" ] || uv venv --python 3.12 "$V"
uv pip install --python "$V/bin/python" -r "$HERE/requirements.txt"
"$V/bin/python" -c 'from huggingface_hub import snapshot_download as s
for r in ("mlx-community/orpheus-3b-0.1-ft-bf16","mlx-community/snac_24khz","mlx-community/whisper-small-mlx"): print(s(r))'
echo "ok: $V"
