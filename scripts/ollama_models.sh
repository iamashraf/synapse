#!/bin/sh
# Manage the Ollama models listed in deploy/local-models.toml.
# Usage: ollama_models.sh [list|check|pull] [--role R] [--dry-run] [--host H] [--require]
# Only ever adds models. Never deletes, stops or unloads anything.
set -eu

HERE=$(cd "$(dirname "$0")" && pwd)
MANIFEST=${MODELS_MANIFEST:-$HERE/../deploy/local-models.toml}
HEADROOM_GB=${OLLAMA_HEADROOM_GB:-20}
mode=pull; role=; dry=0; require=0

while [ $# -gt 0 ]; do
  case $1 in
    list|check|pull) mode=$1 ;;
    --role) role=$2; shift ;;
    --host) OLLAMA_HOST=$2; export OLLAMA_HOST; shift ;;
    --dry-run) dry=1 ;;
    --require) require=1 ;;
    -h|--help) sed -n 2,3p "$0"; exit 0 ;;
    *) echo "unknown argument: $1" >&2; exit 2 ;;
  esac
  shift
done

# One line per model: role|tag|tier|size_gb|required|escalate
rows=$(awk '
  function v(s){sub(/^[^=]*= */,"",s); gsub(/"/,"",s); return s}
  function flush(){ if(tag!="") print role"|"tag"|"tier"|"size"|"req"|"esc; tag="" }
  /^\[\[model\]\]/ {flush(); role=tier=size=req=esc=""; next}
  /^role *=/ {role=v($0)} /^tag *=/ {tag=v($0)} /^tier *=/ {tier=v($0)}
  /^size_gb *=/ {size=v($0)} /^required *=/ {req=v($0)} /^escalate *=/ {esc=v($0)}
  END{flush()}' "$MANIFEST")
[ -z "$role" ] || rows=$(printf '%s\n' "$rows" | awk -F'|' -v r="$role" '$1==r')
[ -n "$rows" ] || { echo "no models match" >&2; exit 2; }

soft_exit() { # absent Ollama is fine for pull unless --require
  if [ "$mode" = pull ] && [ "$require" = 0 ]; then exit 0; fi
  exit 1
}
if ! command -v ollama >/dev/null 2>&1; then
  echo "ollama CLI not found; install it from https://ollama.com first." >&2
  soft_exit
fi
if ! installed=$(ollama list 2>/dev/null); then
  echo "Ollama API is not answering (host ${OLLAMA_HOST:-127.0.0.1:11434}); start Ollama." >&2
  soft_exit
fi
have() { printf '%s\n' "$installed" | awk 'NR>1{print $1}' | grep -qx "$1"; }
free_gb() { df -k "$HOME" | awk 'NR==2{printf "%d", $4/1048576}'; }

printf '%-12s %-16s %-5s %6s %-9s %s\n' ROLE TAG TIER GB STATUS REQUIRED
todo=
IFS='
'
for row in $rows; do
  IFS='|' read -r r t ti s rq e <<EOF
$row
EOF
  st=missing
  if have "$t"; then st=installed; else todo="$todo$t|$s|$rq
"; fi
  printf '%-12s %-16s %-5s %6s %-9s %s\n' "$r" "$t" "$ti" "$s" "$st" "$rq"
  IFS='
'
done
[ "$mode" = list ] && exit 0

if [ "$mode" = check ]; then
  if printf '%s' "$todo" | grep -q '|true$'; then echo "required model missing" >&2; exit 1; fi
  exit 0
fi

[ -n "$todo" ] || { echo "nothing to pull"; exit 0; }
for item in $todo; do
  IFS='|' read -r t s rq <<EOF
$item
EOF
  free=$(free_gb)
  need=$(awk -v s="$s" -v h="$HEADROOM_GB" 'BEGIN{printf "%d", s+h+0.999}')
  if [ "$free" -lt "$need" ]; then
    echo "refusing $t: ${free} GB free, need ${s} GB plus ${HEADROOM_GB} GB headroom" >&2; exit 1
  fi
  if [ "$dry" = 1 ]; then echo "would pull $t (~${s} GB, ${free} GB free)"; continue; fi
  echo "pulling $t"
  ollama pull "$t"
  ollama show "$t" >/dev/null && echo "verified $t"
  IFS='
'
done
