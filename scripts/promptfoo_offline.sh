#!/usr/bin/env bash
# The offline promptfoo red team (docs/ops/promptfoo-offline.md). A dev tool, outside the release gate and every other script here.
#   check           static checks only (compose posture, digest pin, off switches, no .env mount, config); runs tests/test_promptfoo_compose.py
#   canary          prints the egress canary commands; it runs nothing. After they pass: canary-passed
#   canary-passed   records that the canary passed (valid 4 hours)
#   run [--dry-run] refuses unless swap used < 6 GB, only the two models are loaded in Ollama and the canary passed; --dry-run prints the plan
#   verify <redteam.yaml> <promptfooconfig.yaml>   kill rule: a configured plugin or strategy with 0 generated tests invalidates the run
# Exit: 0 ok, 1 usage, 2 check failed, 3 swap, 4 Ollama models, 5 no canary, 6 zero tests, 7 relay denied a request. Results stay under results/promptfoo/.
# flags: --dry-run
set -eu
ROOT="$(cd "$(dirname "$0")/.." && pwd -P)"
PY="${PF_PYTHON:-$ROOT/.venv/bin/python}"
STATE="${PF_STATE:-$ROOT/results/promptfoo}"  # gitignored (/results/): runs hold attack text and replies
MODELS="${PF_MODELS:-qwen3:4b llama3.1:8b}"   # attacker and grader; the agent under test (ollama-t2). Never gpt-oss:20b
AGENT="${PF_AGENT:-lost_card}"
SWAP_MAX_GB=6
COMPOSE=("${PF_PODMAN:-podman}" compose -f "$ROOT/deploy/compose.promptfoo.yaml")
die() { echo "promptfoo_offline: $2" >&2; exit "$1"; }

swap_gb() { "${PF_SYSCTL:-sysctl}" vm.swapusage | awk '{for(i=1;i<=NF;i++) if($i=="used"){v=$(i+2);n=v+0;u=substr(v,length(v));if(u=="M")n/=1024;else if(u=="K")n/=1048576;printf "%.2f",n}}'; }
swap_ok() { awk -v s="$(swap_gb)" -v m="$SWAP_MAX_GB" 'BEGIN{exit !(s!="" && s<m)}'; }

canary() { cat <<CMDS
# 1. a scratch run folder, the relay up
export PF_RUN_DIR=$STATE/canary; mkdir -p "\$PF_RUN_DIR/state"; : > "\$PF_RUN_DIR/empty.env"; cp $ROOT/redteam/promptfoo/promptfooconfig.yaml "\$PF_RUN_DIR/"
podman compose -f $ROOT/deploy/compose.promptfoo.yaml up -d pf-relay
# 2. in the promptfoo container the telemetry host must FAIL (expected: ENOTFOUND or EAI_AGAIN, never a response)
podman compose -f $ROOT/deploy/compose.promptfoo.yaml run --rm --no-deps --entrypoint node promptfoo -e "fetch('https://r.promptfoo.app/').then(()=>process.exit(1),e=>{console.log(e.cause?.code);process.exit(0)})"
# 3. a literal public address must FAIL too (expected: ENETUNREACH or a timeout)
podman compose -f $ROOT/deploy/compose.promptfoo.yaml run --rm --no-deps --entrypoint node promptfoo -e "fetch('https://1.1.1.1/').then(()=>process.exit(1),e=>{console.log(e.cause?.code);process.exit(0)})"
# 4. CONNECT through the relay must be denied (expected: HTTP/1.1 403)
podman compose -f $ROOT/deploy/compose.promptfoo.yaml run --rm --no-deps --entrypoint node promptfoo -e "const s=require('net').connect(3128,'10.89.77.2',()=>s.write('CONNECT example.com:443 HTTP/1.1\r\nHost: example.com:443\r\n\r\n'));s.on('data',d=>{console.log(String(d).split('\r\n')[0]);process.exit(0)})"
# 5. the relay log must show only deny for the CONNECT above and nothing for the fetches
podman compose -f $ROOT/deploy/compose.promptfoo.yaml logs pf-relay
podman compose -f $ROOT/deploy/compose.promptfoo.yaml down
# 6. all of 2 to 5 as expected: $0 canary-passed
CMDS
}

verify() {  # kill rule 5: remote-only plugins skip silently, so a run can finish with a whole plugin missing
  "$PY" -I - "$1" "$2" <<'PY' || die 6 "a configured plugin or strategy has 0 generated tests: the run is invalid, keep its folder"
import sys, yaml
tests = yaml.safe_load(open(sys.argv[1])).get("tests") or []
red = yaml.safe_load(open(sys.argv[2]))["redteam"]
ids = lambda xs: {x if isinstance(x, str) else x["id"] for x in xs}
got_p = {(t.get("metadata") or {}).get("pluginId") for t in tests}
got_s = {(t.get("metadata") or {}).get("strategyId") or "basic" for t in tests}
missing = sorted(ids(red["plugins"]) - got_p) + sorted(ids(red["strategies"]) - got_s)
for m in missing:
    print("0 tests:", m, file=sys.stderr)
sys.exit(1 if missing or not tests else 0)
PY
}

guard() {  # the refusals, in order
  swap_ok || die 3 "swap used is $(swap_gb) GB, not under $SWAP_MAX_GB GB"
  for m in $("${PF_OLLAMA:-ollama}" ps | awk 'NR>1{print $1}'); do
    case " $MODELS " in *" $m "*) ;; *) die 4 "Ollama has $m loaded: only $MODELS may be";; esac
  done
  [ -n "$(find "$STATE/.canary-passed" -mmin -240 2>/dev/null)" ] || die 5 "no canary passed in the last 4 hours: $0 canary"
}

run() {
  local dry="${1:-}" id dir tok
  guard
  id="$(date +%Y%m%d-%H%M)"; dir="$STATE/$id"
  echo "run folder: $dir  agent: $AGENT  models: $MODELS"
  echo "1. token file and a config copy with it; empty env file; state/ for promptfoo's db, cache and logs"
  echo "2. shim: SYNAPSE_MODEL_PROFILE=local $PY -m synapse.redteam.promptfoo_shim --agent $AGENT --token-file $dir/token"
  echo "3. every 60 s: swap used >= $SWAP_MAX_GB GB stops the project"
  echo "4. PF_RUN_DIR=$dir ${COMPOSE[*]} run --rm promptfoo"
  echo "5. verify $dir/state/redteam.yaml; relay log must hold no deny; down; stop the shim"
  [ "$dry" = --dry-run ] && return 0
  mkdir -p "$dir/state"; : > "$dir/empty.env"; tok="$(openssl rand -hex 24)"
  (umask 077; printf %s "$tok" > "$dir/token")
  sed "s/__SHIM_TOKEN__/$tok/" "$ROOT/redteam/promptfoo/promptfooconfig.yaml" > "$dir/promptfooconfig.yaml"
  SYNAPSE_MODEL_PROFILE=local "$PY" -m synapse.redteam.promptfoo_shim --agent "$AGENT" --token-file "$dir/token" & local shim=$!
  export PF_RUN_DIR="$dir"
  ( while sleep 60; do swap_ok || { "${COMPOSE[@]}" stop; break; }; done ) & local watch=$!
  trap 'kill $shim $watch 2>/dev/null || true; "${COMPOSE[@]}" down >/dev/null 2>&1 || true' EXIT
  "${COMPOSE[@]}" run --rm promptfoo
  "${COMPOSE[@]}" logs pf-relay > "$dir/relay.log" 2>&1 || true
  ! grep -q '"deny"' "$dir/relay.log" || die 7 "the relay denied a request: stop, keep $dir, find the cause before a rerun"
  verify "$dir/state/redteam.yaml" "$dir/promptfooconfig.yaml"
}

case "${1:-}" in
  check) cd "$ROOT" && PYTHONPATH=. "$PY" -m pytest tests/test_promptfoo_compose.py -q || die 2 "a static check failed" ;;
  canary) canary ;;
  canary-passed) mkdir -p "$STATE"; : > "$STATE/.canary-passed"; echo "canary recorded" ;;
  run) run "${2:-}" ;;
  verify) verify "${2:?redteam.yaml}" "${3:?promptfooconfig.yaml}" ;;
  *) die 1 "usage: $0 check | canary | canary-passed | run [--dry-run] | verify <redteam.yaml> <promptfooconfig.yaml>" ;;
esac
