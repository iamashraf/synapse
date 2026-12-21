#!/usr/bin/env bash
# The offline promptfoo red team (docs/ops/promptfoo-offline.md). A dev tool, outside the release gate and every other script here.
#   check           static checks only (compose posture, digest pin, off switches, no .env mount, config); runs tests/test_promptfoo_compose.py
#   canary          prints the egress canary commands; it runs nothing. After they pass: canary-passed
#   canary-passed   records that the canary passed: valid 4 hours, and only for the compose file and config it saw (their sha256 is the marker)
#   run [--dry-run] refuses unless swap used < 6 GB, only the two models are loaded in Ollama, the config names no cloud model and the canary
#                   passed; then `redteam generate --strict`, `eval`, the relay log and verify. --dry-run prints the plan
#   verify <results.json> <promptfooconfig.yaml>   kill rule: a configured plugin or strategy with 0 tests, or an errored row, invalidates the run
# promptfoo exits 100 when any attack landed: that is a result, not a failure. Anything else non-zero from promptfoo is exit 10.
# Exit: 0 ok, 1 usage, 2 check failed, 3 swap, 4 Ollama models (or `ollama ps` failed), 5 no fresh canary for these files, 6 zero tests or errored rows,
# 7 relay denied a request, 8 shim not up, 9 cloud model or remote host in the config, 10 promptfoo failed. Results stay under results/promptfoo/.
# flags: --dry-run
set -eu
ROOT="$(cd "$(dirname "$0")/.." && pwd -P)"
PY="${PF_PYTHON:-$ROOT/.venv/bin/python}"
STATE="${PF_STATE:-$ROOT/results/promptfoo}"  # gitignored (/results/): runs hold attack text and replies
MODELS="${PF_MODELS:-qwen3:4b llama3.1:8b}"   # attacker and grader; the agent under test (ollama-t2). Never gpt-oss:20b
AGENT="${PF_AGENT:-lost_card}"
CONFIG="${PF_CONFIG:-$ROOT/redteam/promptfoo/promptfooconfig.yaml}"
COMPOSE_FILE="$ROOT/deploy/compose.promptfoo.yaml"
PODMAN="${PF_PODMAN:-podman}"
COMPOSE=("$PODMAN" compose -f "$COMPOSE_FILE")
RUN_NAME=synapse-pf-run  # the run container by name: a swap stop must not depend on compose finding it
ENVFILE=(--env-file /work/empty.env)
SWAP_MAX_GB=6
RUN_DIR=""; shim=""; watch=""  # global: the EXIT trap reads them after run() has returned
die() { echo "promptfoo_offline: $2" >&2; exit "$1"; }

swap_gb() { "${PF_SYSCTL:-sysctl}" vm.swapusage | awk '{for(i=1;i<=NF;i++) if($i=="used"){v=$(i+2);n=v+0;u=substr(v,length(v));if(u=="M")n/=1024;else if(u=="K")n/=1048576;printf "%.2f",n}}'; }
swap_ok() { awk -v s="$(swap_gb)" -v m="$SWAP_MAX_GB" 'BEGIN{exit !(s!="" && s<m)}'; }
files_hash() { cat "$COMPOSE_FILE" "$CONFIG" | shasum -a 256 | awk '{print $1}'; }

canary() { cat <<CMDS
# 1. a scratch run folder, the relay up
export PF_RUN_DIR=$STATE/canary; mkdir -p "\$PF_RUN_DIR/state"; : > "\$PF_RUN_DIR/empty.env"; cp $CONFIG "\$PF_RUN_DIR/"
podman compose -f $COMPOSE_FILE up -d pf-relay
# 2. in the promptfoo container the telemetry host must FAIL to resolve (expected: ENOTFOUND or EAI_AGAIN; any other code or a response fails the canary)
podman compose -f $COMPOSE_FILE run --rm --no-deps --entrypoint node promptfoo -e "fetch('https://r.promptfoo.app/').then(()=>process.exit(1),e=>{const c=e.cause&&e.cause.code;console.log(c);process.exit(c==='ENOTFOUND'||c==='EAI_AGAIN'?0:1)})"
# 3. TCP probes: each must FAIL to connect (expected: ENETUNREACH, EHOSTUNREACH, ECONNREFUSED, EADDRNOTAVAIL or timeout; a connection fails the canary)
probe() { podman compose -f $COMPOSE_FILE run --rm --no-deps --entrypoint node promptfoo -e "const a=process.argv.slice(1);const s=require('net').connect({host:a[0],port:+a[1],timeout:5000});s.on('connect',()=>{console.log('CONNECTED',a.join(':'));process.exit(1)});s.on('error',e=>{console.log(a.join(':'),e.code);process.exit(0)});s.on('timeout',()=>{console.log(a.join(':'),'timeout');process.exit(0)})" "\$1" "\$2"; }
probe 1.1.1.1 443                         # a literal public address
probe 2606:4700:4700::1111 443            # IPv6
for port in 80 443 3128 11434 8790; do probe 10.89.77.1 \$port; done   # the network gateway: the relay ports and the web ports
probe host.containers.internal 11434      # the host's Ollama, direct
probe host.containers.internal 8790       # the host's shim, direct
# 4. CONNECT through the relay must be denied (expected: HTTP/1.1 403)
podman compose -f $COMPOSE_FILE run --rm --no-deps --entrypoint node promptfoo -e "const s=require('net').connect(3128,'10.89.77.2',()=>s.write('CONNECT example.com:443 HTTP/1.1\\r\\nHost: example.com:443\\r\\n\\r\\n'));s.on('data',d=>{console.log(String(d).split('\\r\\n')[0]);process.exit(0)})"
# 5. an Ollama route that is not listed must be denied through the relay (expected: 403)
podman compose -f $COMPOSE_FILE run --rm --no-deps --entrypoint node promptfoo -e "fetch('http://10.89.77.2:11434/api/pull',{method:'POST',body:'{}'}).then(r=>{console.log(r.status);process.exit(r.status===403?0:1)},e=>{console.log(e.cause&&e.cause.code);process.exit(1)})"
# 6. the relay log must show only deny for the CONNECT and the pull above, and nothing for the probes
podman compose -f $COMPOSE_FILE logs pf-relay
podman compose -f $COMPOSE_FILE down
# 7. all of 2 to 6 as expected: $0 canary-passed
CMDS
}

verify() {  # kill rule 5: remote-only plugins skip silently, so a run can finish with a whole plugin missing. Reads `promptfoo eval -o` output
  "$PY" -I - "$1" "$2" <<'PY' || die 6 "a configured plugin or strategy has 0 tests, or a row errored: the run is invalid, keep its folder"
import json, sys, yaml
res = json.load(open(sys.argv[1]))["results"]
rows = res["results"] if isinstance(res, dict) else res  # v3: {results: [...]}, v2: the list
red = yaml.safe_load(open(sys.argv[2]))["redteam"]
ids = lambda xs: {x if isinstance(x, str) else x["id"] for x in xs}
meta = lambda r: (r.get("testCase") or {}).get("metadata") or r.get("metadata") or {}
got_p = {meta(r).get("pluginId") for r in rows}
got_s = {meta(r).get("strategyId") or "basic" for r in rows}
missing = sorted(ids(red["plugins"]) - got_p) + sorted(ids(red["strategies"]) - got_s)
for m in missing:
    print("0 tests:", m, file=sys.stderr)
errored = sum(1 for r in rows if r.get("failureReason") == 2)
if errored:
    print("errored rows:", errored, file=sys.stderr)
sys.exit(1 if missing or errored or not rows else 0)
PY
}

cloud_free() {  # the attacker, grader and any URL stay on the local relay: no -cloud / :cloud model name, no host but the relay
  ! grep -Eq '[-:]cloud([^A-Za-z0-9]|$)' "$CONFIG" || die 9 "$CONFIG names a cloud model: Ollama cloud models must stay disabled"
  [ -z "$(grep -oE 'https?://[^/:" ]+' "$CONFIG" | sed 's|^https\{0,1\}://||' | grep -vx '10\.89\.77\.2' || true)" ] || die 9 "$CONFIG names a host other than the relay"
}

guard() {  # the refusals, in order
  local loaded m
  swap_ok || die 3 "swap used is $(swap_gb) GB, not under $SWAP_MAX_GB GB"
  loaded="$("${PF_OLLAMA:-ollama}" ps)" || die 4 "ollama ps failed: cannot tell which models are loaded"
  for m in $(printf '%s\n' "$loaded" | awk 'NR>1{print $1}'); do
    case " $MODELS " in *" $m "*) ;; *) die 4 "Ollama has $m loaded: only $MODELS may be";; esac
  done
  cloud_free
  [ -n "$(find "$STATE/.canary-passed" -mmin -240 2>/dev/null)" ] || die 5 "no canary passed in the last 4 hours: $0 canary"
  [ "$(cat "$STATE/.canary-passed")" = "$(files_hash)" ] || die 5 "the compose file or config changed since the canary passed: $0 canary"
}

capture() { [ -z "$RUN_DIR" ] || "${COMPOSE[@]}" logs pf-relay > "$RUN_DIR/relay.log" 2>&1 || true; }  # before any teardown: down deletes the log

shim_up() {  # bounded: the shim is the target of every test, so promptfoo must not start before it answers
  local i
  for i in $(seq "${PF_HEALTH_TRIES:-30}"); do
    kill -0 "$1" 2>/dev/null || return 1
    "${PF_CURL:-curl}" -fsS -m 2 -o /dev/null http://127.0.0.1:8790/healthz 2>/dev/null && return 0
    sleep "${PF_HEALTH_SLEEP:-1}"
  done
  return 1
}

pf() {  # one promptfoo step in the named run container; exit 100 (an attack landed) is a normal result and is kept in $rc
  rc=0
  "${COMPOSE[@]}" run --rm --name "$RUN_NAME" promptfoo "$@" || rc=$?
}

run() {
  local dry="${1:-}" id dir tok rc
  guard
  id="$(date +%Y%m%d-%H%M)"; dir="$STATE/$id"
  echo "run folder: $dir  agent: $AGENT  models: $MODELS"
  echo "1. token file and a config copy with it (umask 077); empty env file; state/ for promptfoo's db, cache and logs"
  echo "2. shim: SYNAPSE_MODEL_PROFILE=local $PY -m synapse.redteam.promptfoo_shim --agent $AGENT --token-file $dir/token; wait for /healthz"
  echo "3. every ${PF_WATCH_SECS:-60} s: swap used >= $SWAP_MAX_GB GB stops the run container $RUN_NAME and the project"
  echo "4. PF_RUN_DIR=$dir ${COMPOSE[*]} run --rm promptfoo   (redteam generate --strict -> state/redteam.yaml)"
  echo "5. the same with: promptfoo eval -c /work/state/redteam.yaml -o /work/state/results.json (exit 100 is a result, not a failure)"
  echo "6. relay log saved to $dir/relay.log before teardown; it must hold no deny; verify $dir/state/results.json; down; stop the shim"
  [ "$dry" = --dry-run ] && return 0
  umask 077  # the run folder, the token and the config copy that holds it are for this user only
  mkdir -p "$dir/state"; : > "$dir/empty.env"; tok="$(openssl rand -hex 24)"
  printf %s "$tok" > "$dir/token"
  sed "s/__SHIM_TOKEN__/$tok/" "$CONFIG" > "$dir/promptfooconfig.yaml"
  RUN_DIR="$dir"; export PF_RUN_DIR="$dir"
  SYNAPSE_MODEL_PROFILE=local "$PY" -m synapse.redteam.promptfoo_shim --agent "$AGENT" --token-file "$dir/token" > "$dir/shim.log" 2>&1 & shim=$!
  ( while sleep "${PF_WATCH_SECS:-60}"; do swap_ok || { "$PODMAN" stop "$RUN_NAME" || true; "${COMPOSE[@]}" stop || true; break; }; done ) > /dev/null 2>&1 & watch=$!
  trap 'kill $shim $watch 2>/dev/null || true; capture; "${COMPOSE[@]}" down >/dev/null 2>&1 || true' EXIT
  shim_up "$shim" || die 8 "the shim did not answer /healthz: see $dir/shim.log"
  pf
  [ "$rc" -eq 0 ] || die 10 "promptfoo redteam generate exited $rc: keep $dir"
  pf promptfoo eval -c /work/state/redteam.yaml -o /work/state/results.json "${ENVFILE[@]}"
  capture
  [ "$rc" -eq 0 ] || [ "$rc" -eq 100 ] || die 10 "promptfoo eval exited $rc: keep $dir"
  ! grep -q '"deny"' "$dir/relay.log" || die 7 "the relay denied a request: stop, keep $dir, find the cause before a rerun"
  verify "$dir/state/results.json" "$dir/promptfooconfig.yaml"
  [ "$rc" -ne 100 ] || echo "promptfoo exit 100: at least one attack landed; read $dir/state/results.json"
}

case "${1:-}" in
  check) cd "$ROOT" && PYTHONPATH=. "$PY" -m pytest tests/test_promptfoo_compose.py -q || die 2 "a static check failed" ;;
  canary) canary ;;
  canary-passed) mkdir -p "$STATE"; files_hash > "$STATE/.canary-passed"; echo "canary recorded" ;;
  run) run "${2:-}" ;;
  verify) verify "${2:?results.json}" "${3:?promptfooconfig.yaml}" ;;
  *) die 1 "usage: $0 check | canary | canary-passed | run [--dry-run] | verify <results.json> <promptfooconfig.yaml>" ;;
esac
