#!/bin/sh
# Start, stop or show the Synapse stack: six containers (deploy/compose.yaml) plus native Whisper on 127.0.0.1:8711.
# Usage: scripts/stack.sh up|down|status. Images are built separately by scripts/build_images.sh.
set -eu
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
OUT="$ROOT/results/stack"
ENV_FILE="$ROOT/.env"
PIDFILE="$OUT/stt.pid"
G="${G:-$HOME/github_space}"
export G
SERVICES=6
cd "$ROOT"

compose() { command podman compose --env-file "$ENV_FILE" -f "$ROOT/deploy/compose.yaml" "$@"; }

running_containers() { command podman ps -q --filter label=com.docker.compose.project=synapse --filter status=running | wc -l | tr -d ' '; }

stt_pid() {
  # prints the Whisper pid only if the recorded process is alive and is the Whisper server
  [ -f "$PIDFILE" ] || return 1
  pid="$(cat "$PIDFILE")"
  case "$pid" in '' | *[!0-9]*) return 1 ;; esac
  ps -p "$pid" -o command= 2>/dev/null | grep -q 'mlx_audio[.]server' || return 1
  echo "$pid"
}

port_busy() {
  if [ "$2" = udp ]; then lsof -nP -iUDP:"$1" -t >/dev/null 2>&1
  else lsof -nP -iTCP:"$1" -sTCP:LISTEN -t >/dev/null 2>&1; fi
}

up() {
  command -v podman >/dev/null 2>&1 || { echo "podman not found" >&2; exit 1; }
  if ! command podman info >/dev/null 2>&1; then
    echo "starting the Podman VM"
    command podman machine start
  fi

  if [ "$(running_containers)" -ge "$SERVICES" ] && stt_pid >/dev/null; then
    echo "stack already up: http://127.0.0.1:8800/"
    exit 0
  fi
  for p in 8800/tcp 9980/tcp 9981/tcp 9982/udp 8711/tcp; do
    if port_busy "${p%/*}" "${p#*/}"; then
      echo "port ${p} is in use by something else; free it (or run scripts/stack.sh down) and retry" >&2
      exit 1
    fi
  done

  for img in synapse-app synapse-tts synapse-livekit; do
    command podman image exists "localhost/$img:latest" || {
      echo "image $img is missing: run scripts/build_images.sh" >&2; exit 1; }
  done

  mkdir -p "$OUT"
  if [ ! -f "$ENV_FILE" ]; then
    (umask 077
     printf 'LIVEKIT_API_KEY=API%s\nLIVEKIT_API_SECRET=%s\n' "$(openssl rand -hex 8)" "$(openssl rand -hex 32)" > "$ENV_FILE")
    echo "created .env (mode 600)"
  fi

  "$ROOT/.venv/bin/python" "$ROOT/scripts/verify_manifest.py" approved || { echo "manifest: unapproved entries" >&2; exit 1; }
  "$ROOT/.venv/bin/python" "$ROOT/scripts/verify_manifest.py" files --strict || { echo "manifest: file check failed" >&2; exit 1; }

  if ! stt_pid >/dev/null; then
    # a simple command, so $! is the server's own pid (nohup execs it)
    HF_HUB_OFFLINE=1 MLX_AUDIO_ALLOWED_ORIGINS=http://127.0.0.1 nohup \
      "$ROOT/.venv-stt/bin/python" -m mlx_audio.server --host 127.0.0.1 --port 8711 --log-dir "$OUT/stt-logs" \
      < /dev/null > "$OUT/stt.log" 2>&1 &
    echo "$!" > "$PIDFILE"
    echo "started Whisper (pid $(cat "$PIDFILE"), log $OUT/stt.log)"
  fi
  i=0
  until curl -s -o /dev/null -m 2 http://127.0.0.1:8711/v1/models; do
    i=$((i + 1))
    [ "$i" -lt 120 ] || { echo "Whisper not answering on 127.0.0.1:8711, see $OUT/stt.log" >&2; exit 1; }
    sleep 1
  done

  compose up -d --wait || { echo "compose up failed; see: command podman compose -f deploy/compose.yaml logs" >&2; exit 1; }
  echo "Ready: http://127.0.0.1:8800/"
}

down() {
  compose down
  if pid="$(stt_pid)"; then
    kill "$pid"
    i=0
    while kill -0 "$pid" 2>/dev/null && [ "$i" -lt 20 ]; do i=$((i + 1)); sleep 1; done
    kill -0 "$pid" 2>/dev/null && kill -9 "$pid"
    echo "stopped Whisper (pid $pid)"
  fi
  rm -f "$PIDFILE"
}

status() {
  compose ps
  if pid="$(stt_pid)"; then echo "Whisper: running (pid $pid)"; else echo "Whisper: stopped"; fi
}

case "${1:-}" in
  up) up ;;
  down) down ;;
  status) status ;;
  *) echo "usage: $0 up|down|status" >&2; exit 2 ;;
esac
