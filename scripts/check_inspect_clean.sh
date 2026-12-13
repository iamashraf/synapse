#!/bin/sh
# Names-only check of the running stack (the archived secrets rollout runbook): for every container of the compose project (default
# synapse), FAIL when `podman inspect` shows a credential-looking environment name set plainly (synapse.providers.secrets rules)
# or a command, entrypoint or healthcheck carrying a password. Prints container names, variable names and PASS/FAIL, never a
# value: the template keeps only the part before "=", and the command text is matched without being printed. Read-only.
# Usage: scripts/check_inspect_clean.sh [PROJECT]; exit 1 on any FAIL, 2 when podman cannot list containers.
set -eu
ROOT="$(cd "$(dirname "$0")/.." && pwd -P)"
PY="${PYTHON:-$ROOT/.venv/bin/python}"
project="${1:-synapse}"
list="$(podman ps --filter "label=com.docker.compose.project=$project" --format '{{.Names}}')" || { echo "podman ps failed" >&2; exit 2; }
[ -n "$list" ] || { echo "no running containers in project $project"; exit 2; }
rc=0
for c in $list; do
  # set (non-empty) variables only: the template prints the name when the part after "=" is not empty, never that part
  names="$(podman inspect --format '{{range .Config.Env}}{{$p := split . "="}}{{if index $p 1}}{{index $p 0}} {{end}}{{end}}' "$c")"
  # a URL with a password in any value (DATABASE_URL=postgresql://user:pass@...): matched in the pipe, only the name is kept
  url="$(podman inspect --format '{{range .Config.Env}}{{println .}}{{end}}' "$c" | grep -Eo '^[A-Z0-9_]+=[a-z+]+://[^/ :@]*:[^/ @]+@' | cut -d= -f1 | tr '\n' ' ')" || url=""
  bad="$(printf '%s' "$names" | PYTHONPATH="$ROOT" "$PY" -c 'import sys
from synapse.providers.secrets import plain_secret_names
print(" ".join(plain_secret_names({n: "x" for n in sys.stdin.read().split()})))')"
  [ -z "$url" ] || bad="$bad ${url}(url with a password)"
  if podman inspect --format '{{join .Config.Cmd " "}} {{join .Config.Entrypoint " "}} {{if .Config.Healthcheck}}{{join .Config.Healthcheck.Test " "}}{{end}}' "$c" \
      | grep -Eq -- '--requirepass|://[^/ :@]*:[^/ @]+@'; then
    bad="$bad (command carries a password)"
  fi
  if [ -n "$(printf '%s' "$bad" | tr -d ' ')" ]; then echo "FAIL $c: $bad"; rc=1; else echo "PASS $c"; fi
done
[ "$rc" = 0 ] && echo "inspect clean: PASS" || echo "inspect clean: FAIL"
exit "$rc"
