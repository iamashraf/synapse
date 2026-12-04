#!/bin/sh
# Usage: make-caller-wav.sh "text to say" out.wav [voice, default am_echo: the enrolled demo caller, not an agent voice]   (Kokoro TTS only, no LLM; 8712 is not published, so go through the tts container)
set -e
text="$1"; out="$2"; voice="${3:-am_echo}"
podman exec -i synapse-tts-1 python -c "
import sys, json, urllib.request
r = urllib.request.Request('http://127.0.0.1:8712/v1/audio/speech', json.dumps({'model':'kokoro','input':sys.argv[1],'voice':sys.argv[2],'response_format':'wav'}).encode(), {'Content-Type':'application/json','X-Synapse-Priority':'warm'})
sys.stdout.buffer.write(urllib.request.urlopen(r, timeout=60).read())" "$text" "$voice" > "$out.raw"
ffmpeg -y -loglevel error -i "$out.raw" -ar 16000 -ac 1 "$out" && rm "$out.raw"
