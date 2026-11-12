#!/bin/sh
# Start the whole local stack for a hand-run call, then print the URL. Ctrl-C stops everything.
# Needs the sibling repos livekit-quic-spikes (MoQ server, STT), claude-code-tts-local (TTS) and client-sdk-js (dist).
# Loopback only. Every process dies by itself after 30 min. Logs and the audit log go to results/stack/.
set -e
cd "$(dirname "$0")/.."
ROOT=$PWD
G=${G:-$HOME/github_space}
OUT=$ROOT/results/stack
PY=$ROOT/.venv/bin/python
mkdir -p "$OUT"
rm -f "$OUT"/*.log "$OUT/audit.jsonl"
pids=""
trap 'kill $pids $(cat "$G/livekit-quic-spikes/moq/voice/server.pid" 2>/dev/null) 2>/dev/null; exit' INT TERM EXIT
run() { name=$1; shift; perl -e 'alarm 1800; exec @ARGV' "$@" > "$OUT/$name.log" 2>&1 & pids="$pids $!"; echo "started $name"; }
up() { for i in $(seq 1 ${2:-60}); do curl -s -o /dev/null "$1" && return 0; sleep 1; done; echo "not up: $1" >&2; exit 1; }

sh "$G/livekit-quic-spikes/moq/voice/start.sh" || { echo "STT failed, see $G/livekit-quic-spikes/moq/voice/server.log" >&2; exit 1; }
(cd "$G/claude-code-tts-local" && run tts .venv/bin/python server.py)
up http://127.0.0.1:8712/v1/models 120

cat > "$OUT/livekit.yaml" <<YAML
port: 9980
rtc:
  udp_port: 9982-9983
  tcp_port: 0
  enable_loopback_candidate: true
  interfaces:
    includes: [lo0]
  ips:
    includes: [127.0.0.1/32]
webtransport:
  port: 9990
  allowed_origins: [http://127.0.0.1:8800]
keys:
  devkey: secret
YAML
run livekit "$G/livekit-quic-spikes/moq/bin/livekit-server" --dev --bind 127.0.0.1 --node-ip 127.0.0.1 --config "$OUT/livekit.yaml"
for i in $(seq 1 20); do HASH=$(grep -o '"certHash": "[0-9a-f]*"' "$OUT/livekit.log" | head -1 | grep -o '[0-9a-f]\{64\}') && [ -n "$HASH" ] && break; sleep 1; done
[ -n "$HASH" ] || { echo "no cert hash in $OUT/livekit.log" >&2; exit 1; }

export PYTHONPATH=$ROOT LIVEKIT_API_KEY=devkey LIVEKIT_API_SECRET=secret
export STT_URL=http://127.0.0.1:8711/v1 TTS_URL=http://127.0.0.1:8712/v1 CALLSTATE_URL=http://127.0.0.1:8800
export MEMORY_URL=http://127.0.0.1:8801
LIVEKIT_URL=http://127.0.0.1:9980 LIVEKIT_WS_URL=ws://127.0.0.1:9980 LIVEKIT_WT_PORT=9990 LIVEKIT_WT_CERT_HASH=$HASH \
  SDK_DIST=${SDK_DIST:-$G/client-sdk-js/dist} AUDIT_LOG=$OUT/audit.jsonl run callstate "$PY" -m synapse.callstate
MEMORY_DB=$OUT/memory.db run memory "$PY" -m synapse.memory
LIVEKIT_URL=ws://127.0.0.1:9980 run front_door "$PY" -m synapse.workers.front_door start
LIVEKIT_URL=ws://127.0.0.1:9980 run lost_card "$PY" -m synapse.workers.lost_card start
up http://127.0.0.1:8800/ 20
for i in $(seq 1 90); do grep -q "registered worker" "$OUT/front_door.log" && grep -q "registered worker" "$OUT/lost_card.log" && break; sleep 1; done

cat <<MSG

Ready. Open http://127.0.0.1:8800/ in Chrome, click Call, and speak.
Test customer: C1001, PIN 4821, card last 4 1111 (use the on-page keypad). Cards: debit 1111, credit 2222.
Audit log: $OUT/audit.jsonl   Memory db: $OUT/memory.db   Logs: $OUT/*.log
MSG
wait
