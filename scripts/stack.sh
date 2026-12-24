#!/bin/sh
# Start, stop or inspect the Synapse stack: fourteen containers (agent runs AGENT_REPLICAS replicas, default five; six are Langfuse unless STACK_LANGFUSE=0) (deploy/compose.yaml, compose project "synapse")
# plus native Whisper on 127.0.0.1:8711. Images are built by scripts/build_images.sh; scripts/setup.sh does both.
# Usage: STACK_MTLS=1 scripts/stack.sh up [--test] (up refuses without it: ground_check) | down (down needs STACK_CONFIRM_DESTROY=1; to wipe state use scripts/scratch_reset) | status | logs [service]
set -eu
ROOT="$(cd "$(dirname "$0")/.." && pwd -P)"
# STACK_MTLS is strict like SYNAPSE_REQUIRE_TLS (synapse/tls/switch.py): "true" or "yes" must not silently give the plaintext stack. Unset, 0 or 1 only.
case "${STACK_MTLS-0}" in 0 | 1) ;; *) echo "STACK_MTLS must be unset, 0 or 1 (got '$STACK_MTLS'); nothing started" >&2; exit 1 ;; esac
# STACK_MTLS, STACK_DEMO, STACK_MCP, STACK_OTEL, STACK_LANGFUSE, STUDIO_USE_ANT_LOGIN and STACK_QUIC each change the stack's overlays or transport, so a recreate from a shell without them would silently drop it.
# A value set in the shell is remembered ($OUT/choice.<name>) and used until it is set again; 0 drops it (STACK_LANGFUSE is on by default: 1 drops its 0).
# STACK_LANGFUSE=0 leaves out the six Langfuse services and turns tracing off (the langfuse compose profile and an empty LANGFUSE_HOST).
# STACK_QUIC is off by default (stock LiveKit over WebRTC); STACK_QUIC=1 is the opt-in QUIC caller, which needs STACK_MTLS=1 and the forks (docs/ref-quic-mode.md).
OUT="$ROOT/results/stack"
remember_choices() {
  for k in STACK_MTLS STACK_DEMO STACK_MCP STACK_OTEL STACK_LANGFUSE STUDIO_USE_ANT_LOGIN STACK_QUIC; do
    f="${STACK_CHOICE_DIR:-$OUT}/choice.$k"  # the tests point STACK_CHOICE_DIR away from the machine's own choices
    eval "v=\${$k-}"
    case "$v" in
      "") if [ -f "$f" ]; then v="$(cat "$f")"; export "$k=$v"; echo "$k=$v (remembered in $f; set $k=$([ "$k" = STACK_LANGFUSE ] && echo 1 || echo 0) to drop it)" >&2; fi ;;
      0 | 1) case "${1-}" in "" | status | logs) ;; *) mkdir -p "${f%/*}"; echo "$v" > "$f" ;; esac ;;
      *) echo "$k must be unset, 0 or 1 (got '$v'); nothing started" >&2; exit 1 ;;
    esac
  done
  # the model profile is remembered like the overlays (its values are cloud|local, not 0|1); a bad value is refused below
  f="${STACK_CHOICE_DIR:-$OUT}/choice.SYNAPSE_MODEL_PROFILE"
  case "${SYNAPSE_MODEL_PROFILE-}" in
    "") if [ -f "$f" ]; then export SYNAPSE_MODEL_PROFILE="$(cat "$f")"; echo "SYNAPSE_MODEL_PROFILE=$SYNAPSE_MODEL_PROFILE (remembered in $f; set SYNAPSE_MODEL_PROFILE=cloud to drop it)" >&2; fi ;;
    cloud | local) case "${1-}" in "" | status | logs) ;; *) mkdir -p "${f%/*}"; echo "$SYNAPSE_MODEL_PROFILE" > "$f" ;; esac ;;
  esac
  case "${1-}" in "" | status | logs | down) return 0 ;; esac
  [ "${STACK_MCP:-0}" != 1 ] || [ "${STACK_MTLS:-0}" = 1 ] || { echo "STACK_MCP=1 needs STACK_MTLS=1 (or set STACK_MCP=0); nothing started" >&2; exit 1; }
  [ "${STUDIO_USE_ANT_LOGIN:-0}" != 1 ] || [ "${STACK_DEMO:-0}" = 1 ] || { echo "STUDIO_USE_ANT_LOGIN=1 needs STACK_DEMO=1 (or set STUDIO_USE_ANT_LOGIN=0); nothing started" >&2; exit 1; }
  [ "${STACK_QUIC:-0}" != 1 ] || [ "${STACK_MTLS:-0}" = 1 ] || { echo "STACK_QUIC=1 needs STACK_MTLS=1 (or set STACK_QUIC=0); nothing started" >&2; exit 1; }
}
remember_choices "${1-}"
# STACK_CONSOLE_TLS=1 (with STACK_MTLS=1 only) adds the console at https://console.localhost:8943; strict like STACK_MTLS
case "${STACK_CONSOLE_TLS-0}" in 0 | 1) ;; *) echo "STACK_CONSOLE_TLS must be unset, 0 or 1 (got '$STACK_CONSOLE_TLS'); nothing started" >&2; exit 1 ;; esac
if [ "${STACK_CONSOLE_TLS:-0}" = 1 ] && [ "${STACK_MTLS:-0}" != 1 ]; then echo "STACK_CONSOLE_TLS=1 needs STACK_MTLS=1; nothing started" >&2; exit 1; fi
# STACK_TTS_MLX=1 (opt in): speech from a second host-native mlx_audio process (Kokoro on Metal, 127.0.0.1:8713) instead of the tts container; strict like STACK_MTLS.
# The container stays in the stack, so unsetting the flag is the whole rollback.
# A value in the gitignored .env counts too; the shell wins.
if [ -z "${STACK_TTS_MLX+x}" ] && [ -f "$ROOT/.env" ]; then v="$(sed -n 's/^STACK_TTS_MLX=//p' "$ROOT/.env" | tail -1)"; [ -z "$v" ] || export STACK_TTS_MLX="$v"; fi
case "${STACK_TTS_MLX-0}" in 0 | 1) ;; *) echo "STACK_TTS_MLX must be unset, 0 or 1 (got '$STACK_TTS_MLX'); nothing started" >&2; exit 1 ;; esac
# SYNAPSE_MODEL_PROFILE=local: every model call goes to Ollama on this Mac (deploy/providers.local.toml, compose.local-models.yaml)
case "${SYNAPSE_MODEL_PROFILE-cloud}" in cloud | local | "") ;; *) echo "SYNAPSE_MODEL_PROFILE must be unset, cloud or local; nothing started" >&2; exit 1 ;; esac
if [ "${SYNAPSE_MODEL_PROFILE:-cloud}" = local ]; then
  [ "${STUDIO_USE_ANT_LOGIN:-0}" = 1 ] && { echo "SYNAPSE_MODEL_PROFILE=local mounts no ant login: set STUDIO_USE_ANT_LOGIN=0; nothing started" >&2; exit 1; }
  export SYNAPSE_MODEL_PROFILE  # the host's own provider check reads the local file too
fi
ENV_FILE="$ROOT/.env"
PIDFILE="$OUT/stt.pid"
PIDFILE_TTS="$OUT/tts-mlx.pid"
# The compose services are listed once, here. The call data folders "callstate memory" (mounted at /data; scripts/scratch_reset deletes
# exactly these) and the six published ports are spelled out where used.
SERVICES="livekit tts callstate memory knowledge agent langfuse-postgres langfuse-clickhouse langfuse-redis langfuse-minio langfuse-web langfuse-worker"
[ "${STACK_LANGFUSE:-1}" = 1 ] || SERVICES="livekit tts callstate memory knowledge agent"
# Ids (not credentials) that stay in .env: the LiveKit key id (make_env), the Langfuse public key and MinIO user, generated when absent.
LF_KEYS="LANGFUSE_PUBLIC_KEY LANGFUSE_MINIO_USER"
# Credentials are files: NAME=path under SECRETS_DIR, mode 600 in 700 folders, made by
# ensure_secret_files (migrated from a .env line when one exists, else generated), never overwritten, never printed. Compose mounts each
# at /run/secrets/<name> (deploy/compose.yaml `secrets:`); livekit/keys is derived from the key id and livekit/api_secret.
SECRET_FILES="LIVEKIT_API_SECRET=livekit/api_secret LANGFUSE_SECRET_KEY=langfuse/secret_key LANGFUSE_NEXTAUTH_SECRET=langfuse/nextauth_secret LANGFUSE_SALT=langfuse/salt LANGFUSE_ENCRYPTION_KEY=langfuse/encryption_key LANGFUSE_POSTGRES_PASSWORD=langfuse/postgres_password LANGFUSE_CLICKHOUSE_PASSWORD=langfuse/clickhouse_password LANGFUSE_REDIS_AUTH=langfuse/redis_auth LANGFUSE_MINIO_PASSWORD=langfuse/minio_password LANGFUSE_ADMIN_PASSWORD=langfuse/admin_password LANGFUSE_VIEWER_PASSWORD=langfuse/viewer_password TEST_RESET_TOKEN=callstate/test_reset_token MEMORY_JOB_TOKEN=memory/job_token CALLSTATE_PG_PASSWORD=callstate/pg_password CALLSTATE_PG_ADMIN_PASSWORD=callstate/pg_admin_password GRAFANA_ADMIN_PASSWORD=grafana/admin_password OTEL_TRACES_TOKEN=otel/traces_token"
SECRETS_DIR="$ROOT/.secrets"  # not relocatable: compose mounts ../.secrets/... in places that cannot follow an override
export SECRETS_DIR  # absolute: compose resolves the secrets block's file sources from it
# the containers of the one service that has replicas: agent-1 .. agent-N. N is AGENT_REPLICAS (the shell, else .env), else the default in
# `deploy.replicas: ${AGENT_REPLICAS:-5}` in compose. Exported: the process env beats --env-file, so compose and this script agree.
N="${AGENT_REPLICAS:-}"
[ -n "$N" ] || [ ! -f "$ENV_FILE" ] || N="$(sed -n 's/^AGENT_REPLICAS=//p' "$ENV_FILE" | tail -1)"
[ -n "$N" ] || N="$(sed -n '/^  agent:/,/^  [a-z]/s/.*replicas: *\${AGENT_REPLICAS:-\([0-9][0-9]*\)}.*/\1/p' "$ROOT/deploy/compose.yaml" | head -1)"
case "$N" in *[!0-9]* | 0) echo "AGENT_REPLICAS must be a positive integer (got '$N'); nothing started" >&2; exit 1 ;; esac
export AGENT_REPLICAS="$N"
REPLICAS="$(seq 1 "${N:-0}" | sed 's/^/agent-/' | paste -sd' ' -)"
P="${COMPOSE_PROJECT:-synapse}"  # compose.yaml takes its project name from this too: container and volume names derive from it
export COMPOSE_PROJECT="$P"
cd "$ROOT"

# STACK_DEMO=1 layers deploy/compose.demo.yaml (SYNAPSE_DEMO_SEED=1 for console and callstate) on every compose call; default off
# STACK_MTLS=1 layers deploy/compose.mtls.yaml (mutual TLS between services, certificates from scripts/pki.py); default off
compose() {
  # call-state's Postgres, when that is the persisted store (persisted_choice below)
  [ "${STORE_BACKEND:-sqlite}" = postgres ] && set -- -f "$ROOT/deploy/compose.callstate-pg.yaml" --profile callstate-pg "$@"
  # set and empty, never unset: the process env wins over the --env-file in both compose tools, so neither a
  # caller's nor an .env line's profile list can start the otel services; profiles are chosen here
  export COMPOSE_PROFILES=
  # the address the mcp-apps services (which compose.otel.yaml cannot name) export to: empty means off, as with the profile
  export STACK_OTEL_ENDPOINT=
  [ "${STACK_OTEL:-0}" = 1 ] && export STACK_OTEL_ENDPOINT=http://otel-collector:4318
  # STACK_LANGFUSE=0: no langfuse profile, and an empty host (not unset: compose's `-` default form keeps a set, empty value) so the services run with tracing off
  unset STACK_LANGFUSE_HOST
  if [ "${STACK_LANGFUSE:-1}" = 1 ]; then set -- --profile langfuse "$@"; else export STACK_LANGFUSE_HOST=; fi
  # Langfuse's release and environment on every span (deploy/compose.yaml x-trace-labels): the commit synapse-app was built from
  # (its revision label, short; unknown without an image) and the posture. Read on every compose call, so a recreate keeps them.
  SYNAPSE_RELEASE="$(command podman image inspect --format '{{index .Labels "org.opencontainers.image.revision"}}' localhost/synapse-app:latest 2>/dev/null | cut -c1-12)"
  export SYNAPSE_RELEASE="${SYNAPSE_RELEASE:-unknown}" SYNAPSE_TRACE_ENV=stack
  [ "${STACK_DEMO:-0}" = 1 ] && SYNAPSE_TRACE_ENV=demo
  [ "${SYNAPSE_TEST_POSTURE:-}" = 1 ] && SYNAPSE_TRACE_ENV=test
  # STACK_TTS_MLX=1: the overlay sets the agent's TTS_URL, model and health path; first here, so it is the very last file and beats compose.mtls.yaml's TTS_URL
  unset TTS_MLX_URL TTS_MLX_SERVER_NAME
  if [ "${STACK_TTS_MLX:-0}" = 1 ]; then
    if [ "${SYNAPSE_MODEL_PROFILE:-cloud}" = local ]; then
      # the offline agent reaches the host only through the relay, plain TCP: under mTLS TLS runs through it to serve_tts, and the
      # relay's name is not on the stt-server certificate, so the client checks it for `egress` (as STT_SERVER_NAME in compose.local-models-mtls.yaml)
      if [ "${STACK_MTLS:-0}" = 1 ]; then TTS_MLX_URL=https://model-relay:8713/v1 TTS_MLX_SERVER_NAME=egress; else TTS_MLX_URL=http://model-relay:8713/v1; fi
      export TTS_MLX_SERVER_NAME
    elif [ "${STACK_MTLS:-0}" = 1 ]; then TTS_MLX_URL=https://host.containers.internal:8713/v1
    else TTS_MLX_URL=http://host.containers.internal:8713/v1; fi
    export TTS_MLX_URL
    set -- -f "$ROOT/deploy/compose.tts-mlx.yaml" "$@"
    # the relay's forward to the host's 8713 exists only under the flag; it lands after compose.local-models.yaml, whose EGRESS_FORWARD it replaces
    [ "${SYNAPSE_MODEL_PROFILE:-cloud}" = local ] && set -- -f "$ROOT/deploy/compose.tts-mlx-relay.yaml" "$@"
  fi
  # under mTLS the local profile's speech-to-text goes back to Whisper's TLS listener (after compose.local-models.yaml, which it overrides)
  [ "${SYNAPSE_MODEL_PROFILE:-cloud}" = local ] && [ "${STACK_MTLS:-0}" = 1 ] && set -- -f "$ROOT/deploy/compose.local-models-mtls.yaml" "$@"
  # the local model profile's network and mount changes win over every other overlay
  [ "${SYNAPSE_MODEL_PROFILE:-cloud}" = local ] && set -- -f "$ROOT/deploy/compose.local-models.yaml" "$@"
  # STACK_OTEL=1 (`stack.sh otel`): telemetry on. The services get the collector's address and the otel profile starts.
  [ "${STACK_OTEL:-0}" = 1 ] && set -- -f "$ROOT/deploy/compose.otel.yaml" --profile otel "$@"
  # the owner's connector file, mounted at /run/connectors by compose.demo.yaml; unset when absent so the console never reads a missing file
  unset TOOLS_CONNECTORS_FILE
  if [ "${STACK_DEMO:-0}" = 1 ] && [ -f "$ROOT/results/stack/connectors/connectors.json" ]; then export TOOLS_CONNECTORS_FILE=/run/connectors/connectors.json; fi
  # STACK_QUIC=1 (with STACK_MTLS=1): the caller over MoQ (docs/ref-quic-mode.md); after the mTLS and demo-mtls files, whose livekit and callstate values it replaces.
  # The pinned hash is read from the certificate on every call. A due certificate is renewed only by a force-recreate of both livekit
  # (reads it at start) and callstate (pins its hash), so the two never disagree.
  if [ "${STACK_QUIC:-0}" = 1 ] && [ "${STACK_MTLS:-0}" = 1 ]; then
    renew=""
    case " $* " in *" --force-recreate "*) case " $* " in *" livekit "*) case " $* " in *" callstate "*) renew=--renew ;; esac ;; esac ;; esac
    h="$("$ROOT/.venv/bin/python" "$ROOT/scripts/wt_cert.py" "${SYNAPSE_PKI_DIR:-$ROOT/.pki}/webtransport" $renew)" || { echo "quic: no WebTransport certificate (above); nothing started" >&2; exit 1; }
    export LIVEKIT_WT_CERT_HASH="$h" CALLER_LIVEKIT_WS_URL=wss://127.0.0.1:9980  # the one source of the host call-state hands out and the console and customer CSP allow (compose.quic.yaml, compose.demo-mtls.yaml)
    set -- -f "$ROOT/deploy/compose.quic.yaml" "$@"
  fi
  [ "${STACK_DEMO:-0}" = 1 ] && [ "${STACK_MTLS:-0}" = 1 ] && set -- -f "$ROOT/deploy/compose.demo-mtls.yaml" "$@"  # last: restores the https values the demo file replaces
  [ "${STACK_DEMO:-0}" = 1 ] && set -- -f "$ROOT/deploy/compose.demo.yaml" "$@"
  [ "${STACK_MTLS:-0}" = 1 ] && [ "${STACK_CONSOLE_TLS:-0}" = 1 ] && set -- -f "$ROOT/deploy/compose.console-tls.yaml" "$@"
  # STACK_MCP=1 (with STACK_MTLS=1): the MCP server and its two demo apps; after compose.mtls.yaml, whose https values it needs
  [ "${STACK_MCP:-0}" = 1 ] && [ "${STACK_MTLS:-0}" = 1 ] && set -- -f "$ROOT/deploy/compose.mcp-apps.yaml" "$@"
  [ "${STACK_MTLS:-0}" = 1 ] && set -- -f "$ROOT/deploy/compose.mtls.yaml" "$@"
  # the test posture (`up --test`) only: mounts call-state's bank-reset token; a recreate or plain up runs without it
  [ "${SYNAPSE_TEST_POSTURE:-}" = 1 ] && set -- -f "$ROOT/deploy/compose.test.yaml" "$@"
  # demo only, opt in: the studio assistant uses the host `ant` login (read-only mount) instead of its own key file
  [ "${STACK_DEMO:-0}" = 1 ] && [ "${STUDIO_USE_ANT_LOGIN:-0}" = 1 ] && set -- -f "$ROOT/deploy/compose.studio-ant-login.yaml" "$@"
  command podman compose --env-file "$ENV_FILE" -f "$ROOT/deploy/compose.yaml" "$@"
}

demo_banner() { [ "${STACK_DEMO:-0}" = 1 ] && echo "DEMO MODE: STACK_DEMO=1, demo accounts and /demo/simulator are ON (compose.demo.yaml layered)" >&2; return 0; }

# demo only: whether the owner's connector file is in place. Absent is NOT YET (connector tools off), never a failure.
connectors_line() {
  [ "${STACK_DEMO:-0}" = 1 ] || return 0
  if [ -f "$OUT/connectors/connectors.json" ]; then echo "connectors  ready ($OUT/connectors/connectors.json)"
  else echo "connectors  NOT YET: owner file $OUT/connectors/connectors.json absent; connector tools are off"; fi
}

# the WebTransport certificate's expiry (STACK_QUIC=1): a due one is renewed only by `recreate livekit callstate`
quic_cert_line() {
  [ "${STACK_QUIC:-0}" = 1 ] && [ "${STACK_MTLS:-0}" = 1 ] || return 0
  d="$("$ROOT/.venv/bin/python" "$ROOT/scripts/wt_cert.py" "${SYNAPSE_PKI_DIR:-$ROOT/.pki}/webtransport" --days 2>/dev/null)" || d=""
  case "$d" in
    "") echo "quic cert   MISSING: the next up or recreate of livekit and callstate writes it" ;;
    -*) echo "quic cert   EXPIRED: run scripts/stack.sh recreate livekit callstate" ;;
    0 | 1 | 2) echo "quic cert   WARN: $d days left; run scripts/stack.sh recreate livekit callstate" ;;
    *) echo "quic cert   $d days left" ;;
  esac
}

project_containers() { command podman ps -aq --filter label=com.docker.compose.project=synapse 2>/dev/null | wc -l | tr -d ' '; }
[ "${STACK_MTLS:-0}" = 1 ] && SERVICES="livekit livekit-tls ${SERVICES#livekit } stt-relay ground-relay"  # stt-relay: builder voice input; ground-relay: knowledge's way to its grounding providers; listed so status shows them missing
[ "${SYNAPSE_MODEL_PROFILE:-cloud}" = local ] && SERVICES="$SERVICES model-relay"
[ "${STACK_CONSOLE_TLS:-0}" = 1 ] && SERVICES="$SERVICES console-tls"
SERVICES="$SERVICES console"
[ "${STACK_DEMO:-0}" = 1 ] && SERVICES="$SERVICES customer"  # the customer page is a demo overlay service (compose.demo.yaml)
PKI_PIDFILE="$OUT/pki-watch.pid"

# mTLS (STACK_MTLS=1 only): issue short-lived certificates from the local CA, check them, keep a renewer running.
mtls_prepare() {
  echo "MTLS MODE: STACK_MTLS=1, compose.mtls.yaml layered; call page is https://127.0.0.1:8800/ (trust the local CA, .pki/ca/ca.crt)" >&2
  py="$ROOT/.venv/bin/python"
  "$py" "$ROOT/scripts/pki.py" init --if-absent && "$py" "$ROOT/scripts/pki.py" renew \
    && "$py" "$ROOT/scripts/pki.py" check --min-hours 1 || { echo "certificates not ready (above); nothing started" >&2; exit 1; }
  if ! { [ -f "$PKI_PIDFILE" ] && ps -p "$(cat "$PKI_PIDFILE")" -o command= 2>/dev/null | grep -q 'scripts/pki[.]py watch'; }; then
    mkdir -p "$OUT"
    nohup "$py" "$ROOT/scripts/pki.py" watch --interval 3600 --on-renew "$ROOT/scripts/restart_langfuse.sh" < /dev/null > "$OUT/pki-watch.log" 2>&1 &
    echo "$!" > "$PKI_PIDFILE"
    echo "started the certificate renewer (pid $!, log $OUT/pki-watch.log)"
  fi
}

# Secrets presence check (names only, never values). Runs before the ensure_* calls, which create what is missing, so it can say what is missing.
init_check() {
  [ -x "$ROOT/.venv/bin/python" ] || { [ "${SYNAPSE_REQUIRE_INIT:-0}" = 1 ] && { echo "run scripts/synapse init; nothing started" >&2; exit 1; }; echo "init check skipped: no .venv/bin/python (run scripts/synapse init once the venv exists)" >&2; return 0; }
  ( cd "$ROOT" && SYNAPSE_ROOT="$ROOT" .venv/bin/python -m synapse.setup doctor --brief >&2 ) && return 0
  [ "${SYNAPSE_REQUIRE_INIT:-0}" = 1 ] && { echo "run scripts/synapse init; nothing started" >&2; exit 1; }
  echo "warning: secrets missing (above); up creates most of them, scripts/synapse init creates all" >&2
}

stt_pid() {
  # prints the Whisper pid only if the recorded process is alive and is the Whisper server
  [ -f "$PIDFILE" ] || return 1
  pid="$(cat "$PIDFILE")"
  case "$pid" in '' | *[!0-9]*) return 1 ;; esac
  ps -p "$pid" -o command= 2>/dev/null | grep -Eq 'mlx_audio[.]server|synapse[.]tls[.]serve_stt' || return 1
  echo "$pid"
}

stt_healthy() { stt_curl ops -s -o /dev/null -m 2 "$(stt_scheme)://127.0.0.1:8711/v1/models"; }
# the console's Open trace link (Langfuse on the host), followed by the browser: https when langfuse-tls serves it (STACK_MTLS=1).
# A set value wins, empty included (no link)
console_trace_url() { export CONSOLE_TRACE_URL="${CONSOLE_TRACE_URL-$([ "${STACK_MTLS:-0}" = 1 ] && echo https || echo http)://127.0.0.1:3000}"; }
stt_scheme() { if [ "${STACK_MTLS:-0}" = 1 ]; then echo https; else echo http; fi; }

# Whisper loads its model on the first request, and one first caller turn took about 5 s for it (the Task 7 analysis).
# So after it reports healthy, one short synthetic clip goes through the route the worker uses (the OpenAI
# transcription route, this model, a WAV file) and the first caller turn is not the cold one. Bounded by -m; a failure
# is reported and never fails the start. The clip is made on the spot; nothing is downloaded.
STT_BASE="${STT_BASE:-http://127.0.0.1:8711/v1}"
[ "${STACK_MTLS:-0}" = 1 ] && STT_BASE="https://${STT_BASE#http://}"
# STACK_MTLS=1: Whisper is synapse.tls.serve_stt (mTLS); the host's own calls present the ops (health) or agent (warm-up) certificate
live_pki="${SYNAPSE_PKI_DIR:-$ROOT/.pki}/live"
stt_curl() {  # stt_curl IDENTITY curl-args...
  if [ "${STACK_MTLS:-0}" = 1 ]; then
    id="$1"; shift
    curl --cacert "$live_pki/$id-client/ca.crt" --cert "$live_pki/$id-client/tls.crt" --key "$live_pki/$id-client/tls.key" "$@"
  else shift; curl "$@"; fi
}
STT_MODEL="${STT_MODEL:-mlx-community/whisper-large-v3-turbo-asr-fp16}"  # the model synapse/workers/agent.py asks for (a test compares the default)
warm_stt() {
  clip="$OUT/warm-stt.wav"
  if "$ROOT/.venv/bin/python" -c 'import math, struct, sys, wave
w = wave.open(sys.argv[1], "wb"); w.setnchannels(1); w.setsampwidth(2); w.setframerate(16000)
w.writeframes(b"".join(struct.pack("<h", int(2000 * math.sin(2 * math.pi * 220 * i / 16000))) for i in range(16000)))' "$clip" \
    && stt_curl agent -s -o /dev/null -m 60 --fail -F "file=@$clip;type=audio/wav" -F "model=$STT_MODEL" -F response_format=json "$STT_BASE/audio/transcriptions"; then
    echo "warmed Whisper with one synthetic clip"
  else
    echo "could not warm Whisper (the first caller turn may be slow); the start goes on" >&2
  fi
  rm -f "$clip"
}

# STACK_TTS_MLX=1: the second mlx_audio process. Same pidfile, health and mTLS handling as Whisper, port 8713. The model
# loads on the first request, so each voice the worker uses is asked for once before compose starts (first audio ~0.3 s, not a cold 2 s+).
TTS_MLX_MODEL="${TTS_MLX_MODEL:-mlx-community/Kokoro-82M-bf16}"  # what deploy/compose.tts-mlx.yaml sets as TTS_MODEL (a test compares the two)
tts_mlx_pid() {
  [ -f "$PIDFILE_TTS" ] || return 1
  pid="$(cat "$PIDFILE_TTS")"
  case "$pid" in '' | *[!0-9]*) return 1 ;; esac
  ps -p "$pid" -o command= 2>/dev/null | grep -Eq 'mlx_audio[.]server|synapse[.]tls[.]serve_tts' || return 1
  echo "$pid"
}
# STACK_TTS_MLX=1 refuses to start (up, recreate) while any manifest [[file]] still has a zero hash or REVISION_PLACEHOLDER: those MLX entries are
# optional, so `files --strict` skips them when absent. Nothing is started or changed.
tts_mlx_manifest_gate() {
  [ "${STACK_TTS_MLX:-0}" = 1 ] || return 0
  bad="$("$ROOT/.venv/bin/python" "$ROOT/scripts/verify_manifest.py" placeholders)" || {
    echo "$bad" >&2
    echo "STACK_TTS_MLX=1: the manifest entries above are unfilled placeholders (zero hash or REVISION_PLACEHOLDER); fill them as in the MLX speech runbook (step 0); nothing started" >&2
    exit 1; }
}
# misaki (Kokoro's phonemizer) runs an unpinned spacy.cli.download("en_core_web_sm") on first speech when the model is absent. The manifest-pinned
# wheel is installed by scripts/setup.sh; without it the flag is refused, so nothing is fetched at call time.
tts_mlx_spacy_gate() {
  [ "${STACK_TTS_MLX:-0}" = 1 ] || return 0
  "$ROOT/.venv-stt/bin/python" -c "import spacy.util, sys; sys.exit(0 if spacy.util.is_package('en_core_web_sm') else 1)" >/dev/null 2>&1 || {
    echo "STACK_TTS_MLX=1: en_core_web_sm is not installed in .venv-stt (misaki would download an unpinned copy on first speech); put the manifest-pinned wheel models/en_core_web_sm-3.8.0-py3-none-any.whl in place and run scripts/setup.sh; nothing started" >&2
    exit 1; }
}
tts_mlx_healthy() { stt_curl ops -s -o /dev/null -m 2 --fail "$(stt_scheme)://127.0.0.1:8713/v1/models"; }
warm_tts_mlx() {
  for voice in af_heart am_liam; do
    if stt_curl agent -s -o /dev/null -m 120 --fail -H 'Content-Type: application/json' \
         -d "{\"model\":\"$TTS_MLX_MODEL\",\"input\":\"Warming up.\",\"voice\":\"$voice\",\"response_format\":\"wav\"}" "$(stt_scheme)://127.0.0.1:8713/v1/audio/speech"; then
      echo "warmed the MLX speech server with voice $voice"
    else
      echo "could not warm the MLX speech server with voice $voice (the first caller turn may be slow); the start goes on" >&2
    fi
  done
}

port_busy() {
  if [ "$2" = udp ]; then lsof -nP -iUDP:"$1" -t >/dev/null 2>&1
  else lsof -nP -iTCP:"$1" -sTCP:LISTEN -t >/dev/null 2>&1; fi
}

# "state health ports" for one compose service; "absent - -" when it has no container
service_line() {
  c="synapse-$1"
  st="$(command podman inspect --format '{{.State.Status}} {{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}' "$c" 2>/dev/null)" \
    || { echo "absent - -"; return 0; }
  # inspect, not `podman port`: port can hang forever on a loaded machine while inspect answers
  ports="$(command podman inspect --format '{{range $p, $bs := .NetworkSettings.Ports}}{{range $bs}}{{$p}}={{.HostIp}}:{{.HostPort}}{{"\n"}}{{end}}{{end}}' "$c" 2>/dev/null | sed '/^$/d' | paste -sd, -)"
  echo "$st ${ports:--}"
}

# prints one line per service; returns 0 only if every service is running and healthy
report() {
  ok=0
  for s in $SERVICES; do
    case "$s" in agent) names="$REPLICAS" ;; *) names="$s" ;; esac
    for n in $names; do
      case "$s" in agent) c="$n" ;; *) c="$n-1" ;; esac
      line="$(service_line "$c")"
      printf '%-11s %s\n' "$n" "$line"
      case "$line" in "running healthy "*) ;; "exited "*) [ "$n" = tts ] && [ "${STACK_TTS_MLX:-0}" = 1 ] || ok=1 ;; *) ok=1 ;; esac  # exited tts is the idle fallback; the tts-mlx check below fails if the host speech is down
    done
  done
  if stt_pid >/dev/null && stt_healthy; then printf '%-11s %s\n' whisper "running healthy 8711/tcp=127.0.0.1:8711"
  elif [ "${STACK_MTLS:-0}" != 1 ] && stt_pid >/dev/null; then
    printf '%-11s %s\n' whisper "running unhealthy - (no answer over http; a mTLS stack needs STACK_MTLS=1)"; ok=1
  else printf '%-11s %s\n' whisper "stopped - -"; ok=1; fi
  # the studio profile starts only with `stack.sh studio`: listed when present, never a failure (studio-assistant has no health check)
  for n in studio studio-assistant; do line="$(service_line "$n-1")"; [ "${line%% *}" = absent ] || printf '%-11s %s\n' "$n" "$line"; done
  if [ "${STACK_TTS_MLX:-0}" = 1 ]; then
    if tts_mlx_pid >/dev/null && tts_mlx_healthy; then printf '%-11s %s\n' tts-mlx "running healthy 8713/tcp=127.0.0.1:8713"
    else printf '%-11s %s\n' tts-mlx "stopped - -"; ok=1; fi
  fi
  return "$ok"
}

make_env() {
  # the LiveKit key id only; its secret is a file (ensure_secret_files). A failed openssl leaves no .env
  key="$(openssl rand -hex 8)" || key=""
  if [ "${#key}" -ne 16 ]; then
    echo "could not generate the LiveKit key id (openssl failed); .env not written" >&2; exit 1
  fi
  (umask 077; printf 'LIVEKIT_API_KEY=API%s\n' "$key" > "$ENV_FILE.tmp")
  mv "$ENV_FILE.tmp" "$ENV_FILE"
  echo "created .env (mode 600)"
}

# prints a fresh value for one Langfuse key; fails if openssl does
lf_value() {
  case "$1" in
    LANGFUSE_PUBLIC_KEY) pre="pk-lf-"; n=16 ;;
    LANGFUSE_SECRET_KEY) pre="sk-lf-"; n=16 ;;
    LANGFUSE_NEXTAUTH_SECRET | LANGFUSE_SALT | LANGFUSE_ENCRYPTION_KEY) pre=""; n=32 ;;
    LANGFUSE_MINIO_USER) pre=""; n=12 ;;
    LIVEKIT_API_SECRET) pre=""; n=32 ;;
    *) pre=""; n=24 ;;
  esac
  h="$(openssl rand -hex "$n")" || h=""
  [ "${#h}" -eq $((n * 2)) ] || return 1
  printf '%s%s' "$pre" "$h"
}

# True if any Langfuse volume exists, or if podman cannot say (then refusing is the safe answer).
lf_volumes_exist() {
  v="$(command podman volume ls --format '{{.Name}}' 2>/dev/null)" || return 0
  printf '%s\n' "$v" | grep -q "^${P}_langfuse_"
}

# The only values that are safe to generate anew when Langfuse data exists: both are read from .env at every start.
# Everything else is fixed at first start (store passwords, the project and admin login) or protects stored data (SALT, ENCRYPTION_KEY).
lf_regenerable() { case "$1" in LANGFUSE_NEXTAUTH_SECRET | LANGFUSE_REDIS_AUTH | LANGFUSE_VIEWER_PASSWORD) return 0 ;; *) return 1 ;; esac; }

lf_refuse() {
  cat >&2 <<MSG
$1 is missing or empty (in .env, or its file under $SECRETS_DIR), and Langfuse data already exists (podman volumes ${P}_langfuse_*).
It cannot be generated again: the store and login values apply only on first initialisation, and a new SALT or
ENCRYPTION_KEY makes the stored data unreadable. The only safe path: put the original value back (its .env line or its file) from a copy.
If the data may be lost, scripts/scratch_reset --langfuse deletes it (and every trace); the next up generates every value.
MSG
  exit "${SYNAPSE_REFUSE_RC:-1}"  # ensure-secrets sets 3 (refused); up keeps 1
}

# Creates .env if absent, then appends every missing Langfuse key (mode 600, existing lines untouched). Prints names, never values.
ensure_env() {
  [ -f "$ENV_FILE" ] || make_env
  grep -q "^LIVEKIT_API_KEY=." "$ENV_FILE" || { echo "LIVEKIT_API_KEY is missing or empty in .env. Set it by hand (API plus 16 hex digits), as make_env does." >&2; exit 1; }
  new=""; added=""
  for k in $LF_KEYS; do
    grep -q "^$k=" "$ENV_FILE" && continue
    lf_regenerable "$k" || ! lf_volumes_exist || lf_refuse "$k"
    v="$(lf_value "$k")" || { echo "could not generate $k (openssl failed); .env not changed" >&2; exit 1; }
    new="$new$k=$v
"
    added="$added $k"
  done
  if [ -n "$added" ]; then
    chmod 600 "$ENV_FILE"  # before any secret is appended
    [ -z "$(tail -c1 "$ENV_FILE")" ] || (umask 077; printf '\n' >> "$ENV_FILE")
    (umask 077; printf '%s' "$new" >> "$ENV_FILE")
    echo "added to .env (mode 600):$added"
  fi
  for k in $LF_KEYS; do
    grep -q "^$k=." "$ENV_FILE" && continue
    if lf_regenerable "$k" || ! lf_volumes_exist; then
      echo "$k is missing or empty in .env; delete the line and run STACK_MTLS=1 scripts/stack.sh up to generate it" >&2; exit 1
    fi
    lf_refuse "$k"
  done
  ensure_secret_files
}

# one .env line's value, the way compose reads it: one pair of matching outer quotes removed. Empty when absent.
env_line_value() {
  v="$(sed -n "s/^$1=//p" "$ENV_FILE" 2>/dev/null | head -1)"
  case "$v" in \"*\" | \'*\') v="${v#?}"; v="${v%?}" ;; esac
  printf '%s' "$v"
}

# Every credential file of SECRET_FILES. Present: kept as is (mode set to 600). Absent: the .env line's value when there is one
# (the migration: same value, so the stores and volumes keep working), else a new value, except a data-tied Langfuse value beside
# existing Langfuse data (lf_refuse). Written without a trailing newline under umask 077, never overwritten, never printed.
# write_secret FILE VALUE: a fresh mktemp file (mode 600, O_EXCL, so no stale tmp or symlink is reused) renamed over FILE.
write_secret() {
  t="$(umask 077; mktemp "$(dirname "$1")/.tmp.XXXXXX")" || { echo "could not create a temporary file beside $1" >&2; exit 1; }
  printf '%s' "$2" > "$t" && mv "$t" "$1" || { rm -f "$t"; echo "could not write $1" >&2; exit 1; }
}

ensure_secret_files() {
  for pair in $SECRET_FILES; do
    k="${pair%%=*}"; f="$SECRETS_DIR/${pair#*=}"
    mkdir -p -m 700 "$SECRETS_DIR" "$(dirname "$f")"
    chmod 700 "$SECRETS_DIR" "$(dirname "$f")"  # mkdir -m leaves an existing folder as it was
    if [ -f "$f" ]; then
      [ -s "$f" ] || { echo "$f is empty; delete it and run scripts/stack.sh ensure-secrets (a data-tied value needs the original put back)" >&2; exit 1; }
      chmod 600 "$f"; continue
    fi
    v="$(env_line_value "$k")"; how="migrated from .env"
    if [ -z "$v" ]; then
      case "$k" in LANGFUSE_*) lf_regenerable "$k" || ! lf_volumes_exist || lf_refuse "$k" ;; esac
      case "$k" in TEST_RESET_TOKEN|MEMORY_JOB_TOKEN) v="$(openssl rand -hex 24)" || v="" ;; *) v="$(lf_value "$k")" || v="" ;; esac
      [ -n "$v" ] || { echo "could not generate $k (openssl failed); nothing written" >&2; exit 1; }
      how="generated"
    fi
    write_secret "$f" "$v"
    echo "${pair#*=}: $how (mode 600)"
  done
  # LiveKit's --key-file: "<key id>: <secret>", rewritten only when the two parts changed (a rotation)
  key="$(env_line_value LIVEKIT_API_KEY)"
  [ -n "$key" ] || { echo "LIVEKIT_API_KEY is missing or empty in .env; livekit/keys not derived" >&2; exit 1; }
  f="$SECRETS_DIR/livekit/keys"
  v="$(printf '%s: %s' "$key" "$(cat "$SECRETS_DIR/livekit/api_secret")")"
  if [ ! -f "$f" ] || [ "$(cat "$f")" != "$v" ]; then write_secret "$f" "$v"; echo "livekit/keys: derived (mode 600)"; fi
}

# secrets-check: names, modes and states only, never a value. Exit 1 when a file is missing or wider than 600, or compose carries an inline credential.
secrets_check() {
  rc=0
  shown() { case "$1" in "$SECRETS_DIR"/*) echo ".secrets/${1#"$SECRETS_DIR"/}";; *) echo "${1#"$ROOT"/}";; esac; }
  for pair in $SECRET_FILES "LIVEKIT_KEYS=livekit/keys"; do
    k="${pair%%=*}"; f="$SECRETS_DIR/${pair#*=}"
    if [ ! -f "$f" ]; then printf '%-30s %s\n' "${pair#*=}" "MISSING"; rc=1; continue; fi
    mode="$(stat -f %Lp "$f" 2>/dev/null || stat -c %a "$f")"
    [ "$mode" = 600 ] || rc=1
    line=none
    if grep -q "^$k=" "$ENV_FILE" 2>/dev/null; then
      if [ "$(env_line_value "$k")" = "$(cat "$f")" ]; then line="same as .env (remove the line at rollout step 13)"; else line="DIFFERS from .env"; rc=1; fi
    fi
    printf '%-30s mode %s  %s\n' "${pair#*=}" "$mode" "$line"
  done
  for d in "$SECRETS_DIR" $(for pair in $SECRET_FILES; do dirname "$SECRETS_DIR/${pair#*=}"; done | sort -u); do
    [ -d "$d" ] || continue
    m="$(stat -f %Lp "$d" 2>/dev/null || stat -c %a "$d")"
    [ "$m" = 700 ] || { printf '%-30s folder mode %s (use 700)\n' "${d#"$SECRETS_DIR"/}" "$m"; rc=1; }
  done
  d="$SECRETS_DIR/studio/bundle-keys"  # the studio bundle MAC ring: a 700 folder of 600 key files, ids and modes only
  if [ -d "$d" ]; then
    m="$(stat -f %Lp "$d" 2>/dev/null || stat -c %a "$d")"
    [ "$m" = 700 ] || { printf '%-30s folder mode %s (use 700)\n' "studio/bundle-keys" "$m"; rc=1; }
    for f in "$d"/k*.key; do
      [ -f "$f" ] || continue
      mode="$(stat -f %Lp "$f" 2>/dev/null || stat -c %a "$f")"
      [ "$mode" = 600 ] || rc=1
      printf '%-30s mode %s\n' "studio/bundle-keys/${f##*/}" "$mode"
    done
  fi
  f="$SECRETS_DIR/demo/customer_peer_token"  # a demo direct bind, not moved to /run/secrets yet; absent outside the demo
  if [ -f "$f" ]; then
    mode="$(stat -f %Lp "$f" 2>/dev/null || stat -c %a "$f")"
    [ "$mode" = 600 ] || rc=1
    printf '%-30s mode %s  (demo direct bind)\n' "demo/customer_peer_token" "$mode"
  fi
  # tokens and pepper that `up` makes outside SECRET_FILES (the studio and demo ones only when that part runs): checked when present
  for f in "$ROOT/results/stack/staff_token" "$SECRETS_DIR/studio/token" "$SECRETS_DIR/studio/gateway_token" "$SECRETS_DIR/knowledge/read_token" \
    "$SECRETS_DIR/knowledge/write_token" "$SECRETS_DIR/knowledge/ground_token" "$SECRETS_DIR/knowledge/ground_write_token" \
    "$SECRETS_DIR/knowledge/citemind_token" "$SECRETS_DIR/knowledge/citemind_write_token" \
    "$SECRETS_DIR/knowledge/citesearch_token" "$SECRETS_DIR/knowledge/citesearch_write_token" "$SECRETS_DIR/demo/dob_pepper"; do
    [ -f "$f" ] || continue
    mode="$(stat -f %Lp "$f" 2>/dev/null || stat -c %a "$f")"
    [ "$mode" = 600 ] || rc=1
    printf '%-30s mode %s\n' "$(shown "$f")" "$mode"
  done
  for d in "$SECRETS_DIR/audit/callstate" "$SECRETS_DIR/audit/studio" "$SECRETS_DIR/audit/tools"; do  # audit key rings: a 700 folder of 600 key files
    [ -d "$d" ] || continue
    m="$(stat -f %Lp "$d" 2>/dev/null || stat -c %a "$d")"
    [ "$m" = 700 ] || { printf '%-30s folder mode %s (use 700)\n' "$(shown "$d")" "$m"; rc=1; }
    for f in "$d"/*; do
      [ -f "$f" ] || continue
      mode="$(stat -f %Lp "$f" 2>/dev/null || stat -c %a "$f")"
      [ "$mode" = 600 ] || rc=1
      printf '%-30s mode %s\n' "$(shown "$f")" "$mode"
    done
  done
  "$ROOT/.venv/bin/python" "$ROOT/scripts/check_compose_secrets.py" || rc=1
  return "$rc"
}

# The MAC key of call-state's hash-chained audit log: one 32-byte key, created once, owner-only, git-ignored (.secrets/),
# mounted read-only at /run/audit-keys (deploy/compose.yaml). Never overwritten, never printed.
AUDIT_KEYS="${AUDIT_KEYS:-$ROOT/.secrets/audit/callstate}"
ensure_audit_key() {
  "$ROOT/.venv/bin/python" "$ROOT/scripts/audit_verify.py" keygen --key-dir "$AUDIT_KEYS" --if-absent >/dev/null \
    || { echo "could not create the audit key (AUDIT_KEY_DIR source folder)" >&2; exit 1; }
  "$ROOT/.venv/bin/python" "$ROOT/scripts/audit_verify.py" keygen --key-dir "$ROOT/.secrets/audit/memory" --if-absent >/dev/null \
    || { echo "could not create the memory audit key" >&2; exit 1; }
}

# down and logs only read or tear down, but compose still needs every ${VAR:?} to parse. On a .env from before
# the Langfuse keys, give the missing ones a placeholder in the environment only: nothing is generated or written to .env.
placeholders_for_missing() {
  for k in LIVEKIT_API_KEY $LF_KEYS; do  # ids only: compose renders without the secret files (a down never reads them)
    grep -q "^$k=." "$ENV_FILE" 2>/dev/null || export "$k=unused-placeholder"
  done
}

# Langfuse's page answers on the Mac. After a down and up, Podman's port forward can accept a connection and send nothing back
# while the container is healthy, so a healthy container is not enough.
langfuse_port_ok() {
  [ "${STACK_LANGFUSE:-1}" = 1 ] || return 0  # no Langfuse in this stack
  for t in 1 2 3; do
    if [ "${STACK_MTLS:-0}" = 1 ]; then  # langfuse-tls serves the page over TLS (server-only)
      curl -s -o /dev/null -m 5 --fail --cacert "$live_pki/ops-client/ca.crt" https://127.0.0.1:3000/api/public/health && return 0
    else
      curl -s -o /dev/null -m 5 --fail http://127.0.0.1:3000/api/public/health && return 0
    fi
    [ "$t" -lt 3 ] && sleep 2
  done
  return 1
}

# synapse-app carries the label synapse.src (scripts/app_src_id.sh at build time). Stale = the image has no label or an older one.
app_image_stale() { [ -z "$1" ] || [ "$1" != "$2" ]; }
# sets want (the id of the code the image copies) and have (the label of the image on this machine)
app_image_ids() {
  want="$("$ROOT/scripts/app_src_id.sh" "$ROOT")"
  have="$(command podman image inspect --format '{{index .Labels "synapse.src"}}' localhost/synapse-app:latest 2>/dev/null || true)"
}

stale_image_refusal() { echo "the stack is up on a stale synapse-app image (label ${have:-none}, code $want): run STACK_CONFIRM_DESTROY=1 scripts/stack.sh down, then up" >&2; }

# The staff token shared by console and call-state: created once (48 random hex digits, mode 600), never overwritten, never printed.
# Compose reads it as a secret file, so every command that runs compose calls this first.
ensure_staff_token() {
  f="$OUT/staff_token"
  if [ ! -f "$f" ]; then
    mkdir -p "$OUT"
    t="$(openssl rand -hex 24)" || t=""
    [ "${#t}" -eq 48 ] || { echo "could not generate the staff token (openssl failed)" >&2; exit 1; }
    (umask 077; printf '%s\n' "$t" > "$f.tmp") && mv "$f.tmp" "$f"
  fi
  chmod 600 "$f"
}

# STACK_DEMO=1 only: the date-of-birth pepper call-state needs for chat verify (compose.demo.yaml mounts it read-only). One 64-hex-digit value, mode 600,
# created once, never overwritten, never printed. Demo customers' hashes are derived from it at first start, so do not replace it on a stack that has run.
# Also the customer peer token: shared by call-state and the customer gateway, 48 hex digits, mode 600; replacing it needs both recreated.
ensure_demo_pepper() {
  [ "${STACK_DEMO:-0}" = 1 ] || return 0
  f="$ROOT/.secrets/demo/dob_pepper"
  if [ ! -f "$f" ]; then
    mkdir -p -m 700 "$ROOT/.secrets/demo"
    t="$(openssl rand -hex 32)" || t=""
    [ "${#t}" -eq 64 ] || { echo "could not generate the demo pepper (openssl failed)" >&2; exit 1; }
    (umask 077; printf '%s\n' "$t" > "$f.tmp") && mv "$f.tmp" "$f"
  fi
  chmod 600 "$f"
  f="$ROOT/.secrets/demo/customer_peer_token"
  if [ ! -f "$f" ]; then
    t="$(openssl rand -hex 24)" || t=""
    [ "${#t}" -eq 48 ] || { echo "could not generate the customer peer token (openssl failed)" >&2; exit 1; }
    (umask 077; printf '%s\n' "$t" > "$f.tmp") && mv "$f.tmp" "$f"
  fi
  chmod 600 "$f"
  mkdir -p -m 700 "$ROOT/.secrets/seed" && mkdir -p -m 700 "$ROOT/.secrets/seed/console-bootstrap"  # the console writes the superuser's one-time password here (scripts/seed staff reads it)
  d="$ROOT/.secrets/demo"
  mkdir -p -m 700 "$d/voiceprint" "$d/voiceprint-key"  # compose.demo.yaml mounts both folders; empty means nobody enrolled (scripts/demo_voice_enrol.sh)
  if [ -f "$d/voiceprint/key" ]; then  # one-time move: the key used to sit next to the store it seals
    if [ ! -e "$d/voiceprint-key/key" ]; then
      mv "$d/voiceprint/key" "$d/voiceprint-key/key"
    elif cmp -s "$d/voiceprint/key" "$d/voiceprint-key/key"; then
      rm -f "$d/voiceprint/key"  # a copy left behind
    else
      echo "two different voiceprint keys: $d/voiceprint/key and $d/voiceprint-key/key. Keep the one the store was sealed with and remove the other; nothing started" >&2
      exit 1
    fi
    chmod 600 "$d/voiceprint-key/key"
  fi
}

# call-state takes a shared lock on flows/.lock and the console an exclusive one; an absent file reads as unlocked, so make it
ensure_flows_lock() {
  [ -e "$ROOT/flows/.lock" ] || (umask 077; : > "$ROOT/flows/.lock")
  chmod 600 "$ROOT/flows/.lock"
}

# flows/ runtime copy: the named volume ${P}_flows, filled once from the tracked flows/ (the shipped sample lines and the .lock above).
# The console edits the volume, never the tree. scripts/scratch_reset removes it; the next up reseeds it. A failed copy removes the half-filled volume.
seed_flows_volume() {
  command podman volume exists "${P}_flows" && return 0
  command podman volume create --label "com.docker.compose.project=$P" --label com.docker.compose.volume=flows "${P}_flows" >/dev/null || return 1
  command podman run --rm --user 0 --entrypoint sh -v "${P}_flows:/app/flows" -v "$ROOT/flows:/seed:ro" localhost/synapse-app:latest \
    -c 'cp -a /seed/. /app/flows/ && chown -R app /app/flows' \
    || { command podman volume rm "${P}_flows" >/dev/null 2>&1; echo "could not seed the flows volume from flows/" >&2; return 1; }
}

# plain-HTTP demo mode: the login cookie holds only on 127.0.0.1:8900 when the console runs with this setting
check_console_cookies() {
  grep -q '^ *CONSOLE_INSECURE_LOOPBACK_COOKIES: "1"' "$ROOT/deploy/compose.yaml" || { echo "deploy/compose.yaml: the console service must set CONSOLE_INSECURE_LOOPBACK_COOKIES to \"1\"; refusing to start" >&2; exit 1; }
}

# Knowledge has no search of its own: it asks the grounding providers in deploy/grounding.toml, and reaches them only over mutual TLS. A plain-http
# stack would start knowledge and have it stop at once, so refuse here, before anything starts; a bad or empty grounding file is refused the same way.
# The bank documents folder is only what the Documents pages list (scripts/seed knowledge fills it), but compose bind-mounts it, so it must exist.
ground_check() {
  [ "${STACK_MTLS:-0}" = 1 ] || { echo "knowledge reaches its grounding provider only over mutual TLS: set STACK_MTLS=1 (docs/tech/ground-provider.md); nothing started" >&2; exit 1; }
  "$ROOT/.venv/bin/python" -c 'from synapse.knowledge.ground.config import load_grounding; load_grounding()' >&2 ||
    { echo "deploy/grounding.toml is not usable (above); nothing started" >&2; exit 1; }
  mkdir -p "${KNOWLEDGE_CORPUS_DIR:-$OUT/knowledge/docs}"
}

up() {
  demo_banner
  [ "${STACK_DEMO:-0}" = 1 ] && mkdir -p "$OUT/connectors"  # the bind-mount source must exist; the owner's file inside it may not
  check_console_cookies
  ground_check
  command -v podman >/dev/null 2>&1 || { echo "podman not found" >&2; exit 1; }
  tts_mlx_manifest_gate
  tts_mlx_spacy_gate
  [ "${STACK_MTLS:-0}" = 1 ] && mtls_prepare
  init_check
  if ! command podman info >/dev/null 2>&1; then
    echo "starting the Podman VM"
    command podman machine start
  fi

  # first: compose needs every key in .env, even to remove leftovers
  ensure_env
  console_trace_url
  ensure_audit_key
  ensure_staff_token
  ensure_studio_secrets  # the console mounts the studio gateway token on every up
  ensure_knowledge_read_token  # knowledge and the console mount the answers read token on every up
  ensure_knowledge_write_token  # and the write token (documents and answer review)
  ensure_knowledge_ground_token  # the grounding provider's bearer
  ensure_knowledge_ground_write_token  # and its write bearer (ingest)
  ensure_knowledge_citemind_tokens; ensure_knowledge_citesearch_tokens  # the score-gated providers' read and write bearers
  ensure_flows_lock
  ensure_demo_pepper  # demo only: call-state's date-of-birth pepper
  ensure_tools_audit_key  # demo only: the tool-call chain key
  # the posture comes from the command line only, never from .env: a plain `up` after `up --test` runs the product posture
  case "${1:-}" in
    --test) export SYNAPSE_TEST_POSTURE=1 ;;  # its token file is made by ensure_env, mounted always, read only in this posture
    "") export SYNAPSE_TEST_POSTURE= ;;
    *) usage ;;
  esac
  if report >/dev/null; then
    # recreating call-state alone onto a newer image would leave the workers on older code: refuse, a down then up rebuilds
    app_image_ids
    if app_image_stale "$have" "$want"; then
      stale_image_refusal
      exit 1
    fi
    # compose recreates call-state only if its posture changed
    compose up -d --no-deps --wait callstate || { echo "compose up failed; see: scripts/stack.sh logs" >&2; exit 1; }
    langfuse_port_ok || { echo "Langfuse is healthy in its container but 127.0.0.1:3000 does not answer (Podman's port forward is stuck); run: scripts/stack.sh down, then up" >&2; exit 1; }
    echo "stack already up"; ready; exit 0
  fi
  # a partly-up stack is completed, never torn down: its containers hold our own ports, and the final compose up is --no-recreate
  partial=0
  if [ "$(project_containers)" -gt 0 ] && [ -f "$ENV_FILE" ]; then
    echo "stack partly up; starting only the missing services (nothing is removed or recreated)"
    partial=1
  fi
  for p in 8800/tcp 9980/tcp 9981/tcp 9982/udp 8711/tcp 3000/tcp; do
    [ "$partial" = 1 ] && [ "$p" != 8711/tcp ] && continue
    # our own Whisper may already be serving 8711; reuse it
    [ "$p" = 8711/tcp ] && stt_pid >/dev/null && continue
    if port_busy "${p%/*}" "${p#*/}"; then
      echo "port ${p} is in use by something else; free it (or run STACK_CONFIRM_DESTROY=1 scripts/stack.sh down) and retry" >&2
      exit 1
    fi
  done
  if [ "${STACK_TTS_MLX:-0}" = 1 ] && ! tts_mlx_pid >/dev/null && port_busy 8713 tcp; then
    echo "port 8713/tcp is in use by something else; free it and retry" >&2
    exit 1
  fi

  for img in synapse-app synapse-tts $([ "${STACK_QUIC:-0}" = 1 ] && echo synapse-livekit); do  # synapse-livekit: the QUIC fork build only
    command podman image exists "localhost/$img:latest" || {
      echo "image $img is missing: run scripts/build_images.sh (STACK_QUIC=1 builds synapse-livekit)" >&2; exit 1; }
  done
  [ "${STACK_QUIC:-0}" != 1 ] || [ -f "${SDK_DIST:-$ROOT/vendor/client-sdk-js/dist}/livekit-client.esm.mjs" ] || {
    echo "STACK_QUIC=1: the forked client SDK is not built; run scripts/fetch_forks.sh (docs/ref-quic-mode.md)" >&2; exit 1; }
  # `up` never rebuilds on its own otherwise, so a worker could run older code than the tree; build (cached) only the app image
  app_image_ids
  if app_image_stale "$have" "$want"; then
    echo "rebuilding synapse-app: its source label (${have:-none}) is not the id of the code the image copies ($want)"
    "$ROOT/scripts/build_images.sh" app || { echo "synapse-app build failed" >&2; exit 1; }
  fi
  # the Langfuse images are pinned by digest in compose and pulled by scripts/setup.sh (pull_policy: never)
  refs="$("$ROOT/.venv/bin/python" "$ROOT/scripts/verify_manifest.py" refs "$ROOT/deploy/compose.yaml")" || { echo "manifest: cannot list the pinned images" >&2; exit 1; }
  for ref in $refs; do
    command podman image exists "$ref" || { echo "image $ref is missing: run scripts/setup.sh" >&2; exit 1; }
  done

  mkdir -p "$OUT/callstate" "$OUT/memory" "$ROOT/results/providers"
  seed_flows_volume || exit 1

  # the model providers against compose: egress hosts, key-file mounts, read-only config. It only reports; EGRESS_ALLOW is the owner's to edit.
  "$ROOT/.venv/bin/python" -m synapse.providers check --stack || { echo "provider stack check failed (above); nothing started" >&2; exit 1; }

  "$ROOT/.venv/bin/python" "$ROOT/scripts/verify_manifest.py" approved || { echo "manifest: unapproved entries" >&2; exit 1; }
  "$ROOT/.venv/bin/python" "$ROOT/scripts/verify_manifest.py" files --strict || { echo "manifest: file check failed" >&2; exit 1; }

  if ! stt_pid >/dev/null; then
    # a simple command, so $! is the server's own pid (nohup execs it)
    if [ "${STACK_MTLS:-0}" = 1 ]; then
      HF_HUB_OFFLINE=1 MLX_AUDIO_ALLOWED_ORIGINS=http://127.0.0.1 STT_PROMPT_SHIM="${STT_PROMPT_SHIM:-0}" nohup \
        "$ROOT/.venv-stt/bin/python" -m synapse.tls.serve_stt --folder "$live_pki/stt-server" \
        < /dev/null > "$OUT/stt.log" 2>&1 &
    else
      HF_HUB_OFFLINE=1 MLX_AUDIO_ALLOWED_ORIGINS=http://127.0.0.1 nohup \
        "$ROOT/.venv-stt/bin/python" -m mlx_audio.server --host 127.0.0.1 --port 8711 --log-dir "$OUT/stt-logs" \
        < /dev/null > "$OUT/stt.log" 2>&1 &
    fi
    echo "$!" > "$PIDFILE"
    echo "started Whisper (pid $(cat "$PIDFILE"), log $OUT/stt.log)"
  fi
  i=0
  until stt_healthy; do
    i=$((i + 1))
    [ "$i" -lt 120 ] || { echo "Whisper not answering on 127.0.0.1:8711, see $OUT/stt.log" >&2; exit 1; }
    sleep 1
  done
  warm_stt

  if [ "${STACK_TTS_MLX:-0}" = 1 ]; then
    if ! tts_mlx_pid >/dev/null; then
      if [ "${STACK_MTLS:-0}" = 1 ]; then  # the Whisper certificate (names egress, host.containers.internal): the CA allows no new names
        HF_HUB_OFFLINE=1 MLX_AUDIO_ALLOWED_ORIGINS=http://127.0.0.1 nohup \
          "$ROOT/.venv-stt/bin/python" -m synapse.tls.serve_tts --folder "$live_pki/stt-server" \
          < /dev/null > "$OUT/tts-mlx.log" 2>&1 &
      else
        HF_HUB_OFFLINE=1 MLX_AUDIO_ALLOWED_ORIGINS=http://127.0.0.1 nohup \
          "$ROOT/.venv-stt/bin/python" -m mlx_audio.server --host 127.0.0.1 --port 8713 --log-dir "$OUT/tts-mlx-logs" \
          < /dev/null > "$OUT/tts-mlx.log" 2>&1 &
      fi
      echo "$!" > "$PIDFILE_TTS"
      echo "started the MLX speech server (pid $(cat "$PIDFILE_TTS"), log $OUT/tts-mlx.log)"
    fi
    i=0
    until tts_mlx_healthy; do
      i=$((i + 1))
      [ "$i" -lt 120 ] || { echo "the MLX speech server is not answering on 127.0.0.1:8713, see $OUT/tts-mlx.log (unset STACK_TTS_MLX to use the tts container)" >&2; exit 1; }
      sleep 1
    done
    warm_tts_mlx
  fi

  if [ "$partial" = 1 ]; then up_flags=--no-recreate; else up_flags=; fi
  compose up -d $up_flags --wait || { echo "compose up failed; see: scripts/stack.sh logs" >&2; exit 1; }
  report || { echo "not every service is healthy" >&2; exit 1; }
  quic_cert_line
  langfuse_port_ok || { echo "Langfuse is healthy in its container but 127.0.0.1:3000 does not answer (Podman's port forward is stuck); run: scripts/stack.sh down, then up" >&2; exit 1; }
  ready
}

# Langfuse has no headless way to add a second user (signup is off, the user API is Enterprise-only), so the read-only demo
# login goes in through SQL: org role VIEWER, no project role, password hashed inside the web container (bcryptjs from its pnpm store; a bare require fails there), shown to
# neither the log nor the process list. Safe to rerun: it only inserts or refreshes this one user (viewer@synapse.local).
seed_langfuse_viewer() {
  pw="$(cat "$SECRETS_DIR/langfuse/viewer_password" 2>/dev/null)" || pw=""
  [ -n "$pw" ] || return 0
  h="$(printf '%s' "$pw" | command podman exec -i "$P-langfuse-web-1" node -e "let p='';process.stdin.on('data',d=>p+=d).on('end',()=>process.stdout.write(require('/app/node_modules/.pnpm/'+require('fs').readdirSync('/app/node_modules/.pnpm').find(n=>n.startsWith('bcryptjs@'))+'/node_modules/bcryptjs').hashSync(p,10)))" 2>/dev/null)"
  case "$h" in '$2'[aby]'$'[0-9][0-9]'$'*) [ "${#h}" -eq 60 ] && [ -z "$(printf '%s' "${h#???????}" | tr -d './A-Za-z0-9')" ] ;; *) false ;; esac || { echo "Langfuse viewer login not seeded (could not hash the password)" >&2; return 0; }
  # the hash reaches psql as a variable (\set + :'h' quoting), never spliced into the SQL text
  printf '%s\n' "\\set h '$h'" "INSERT INTO users (id, name, email, password, updated_at) VALUES ('synapse-viewer', 'viewer', 'viewer@synapse.local', :'h', now()) ON CONFLICT (email) DO UPDATE SET password = EXCLUDED.password;" \
    "INSERT INTO organization_memberships (id, org_id, user_id, role, updated_at) VALUES ('synapse-viewer-om', 'synapse', 'synapse-viewer', 'VIEWER', now()) ON CONFLICT (org_id, user_id) DO UPDATE SET role = 'VIEWER';" \
    | PGPASSWORD="$(cat "$SECRETS_DIR/langfuse/postgres_password" 2>/dev/null)" command podman exec -i -e PGPASSWORD "$P-langfuse-postgres-1" psql -q -v ON_ERROR_STOP=1 -U postgres -d postgres >/dev/null 2>&1 \
    || { echo "Langfuse viewer login not seeded (database write failed)" >&2; return 0; }
  echo "Langfuse demo login (read-only VIEWER): viewer@synapse.local, password in $SECRETS_DIR/langfuse/viewer_password"
}

ready() {
  if [ "${STACK_MTLS:-0}" = 1 ]; then echo "Call page: https://127.0.0.1:8800/"; else echo "Call page: http://127.0.0.1:8800/"; fi
  case "$(service_line langfuse-web-1)" in running*)
    echo "Langfuse:  $([ "${STACK_MTLS:-0}" = 1 ] && echo https || echo http)://127.0.0.1:3000/"
    echo "Langfuse login: admin@synapse.local, password in $SECRETS_DIR/langfuse/admin_password"
    seed_langfuse_viewer
    echo "Langfuse shows every masked trace to every login (no per-role limit); use the viewer login for demos." ;; esac
  echo "Console: http://127.0.0.1:8900 (open this exact address)"
  [ "${STACK_CONSOLE_TLS:-0}" = 1 ] && echo "Console (HTTPS): https://console.localhost:8943 (trust the local CA: scripts/synapse trust-ca)"
  echo "First admin: podman exec -it $P-console-1 python -m synapse.console users add NAME --role admin (needs a terminal)"
  if [ "${STACK_DEMO:-0}" = 1 ]; then echo "Test customers C1001, C1002: PIN and card endings in $ROOT/.secrets/seed/bank/bank.env (random per bank, mode 600; never printed)"; fi
}

down() {
  [ $# -eq 0 ] || { echo "refusing 'down $*': down never removes volumes (-v/--volumes would delete every Langfuse tenant's traces); the wipe is scripts/scratch_reset" >&2; exit 64; }
  rc=0
  if [ ! -f "$ENV_FILE" ]; then
    echo "no .env, so compose cannot stop the containers; stopping Whisper only" >&2; rc=1
  else
    # a shell without STACK_CONSOLE_TLS gives compose no console-tls, and console cannot be removed while that sidecar exists
    if command podman container exists "$P-console-tls-1" 2>/dev/null; then command podman rm -f "$P-console-tls-1" >/dev/null || true; fi
    # the studio profile too: compose down skips a profiled service, and its containers would keep the networks in use
    compose --profile studio-assistant down || { echo "compose down failed (is the Podman VM running?); stopping Whisper anyway" >&2; rc=1; }
  fi
  if pid="$(stt_pid)"; then
    kill "$pid"
    i=0
    while kill -0 "$pid" 2>/dev/null && [ "$i" -lt 20 ]; do i=$((i + 1)); sleep 1; done
    if kill -0 "$pid" 2>/dev/null; then kill -9 "$pid"; fi
    echo "stopped Whisper (pid $pid)"
  fi
  rm -f "$PIDFILE"
  # whatever the flag says now: it may have been on at the last up
  if pid="$(tts_mlx_pid)"; then
    kill "$pid"
    i=0
    while kill -0 "$pid" 2>/dev/null && [ "$i" -lt 20 ]; do i=$((i + 1)); sleep 1; done
    if kill -0 "$pid" 2>/dev/null; then kill -9 "$pid"; fi
    echo "stopped the MLX speech server (pid $pid)"
  fi
  rm -f "$PIDFILE_TTS"
  if [ -f "$PKI_PIDFILE" ]; then
    pid="$(cat "$PKI_PIDFILE")"
    case "$pid" in '' | *[!0-9]*) ;; *) ps -p "$pid" -o command= 2>/dev/null | grep -q 'scripts/pki[.]py watch' && { kill "$pid"; echo "stopped the certificate renewer (pid $pid)"; } ;; esac
    rm -f "$PKI_PIDFILE"
  fi

  # done only when the six ports are free and no Synapse Whisper is left (gvproxy may take a moment to let go)
  i=0
  while :; do
    busy=""
    for p in 8800/tcp 9980/tcp 9981/tcp 9982/udp 8711/tcp 3000/tcp; do port_busy "${p%/*}" "${p#*/}" && busy="$busy $p"; done
    left="$(pgrep -f "$ROOT/.venv-stt/bin/python" || true)"
    [ -z "$busy" ] && [ -z "$left" ] && break
    i=$((i + 1))
    if [ "$i" -ge 10 ]; then
      [ -z "$busy" ] || echo "still in use:$busy" >&2
      [ -z "$left" ] || echo "Synapse Whisper process still running: $left" >&2
      return 1
    fi
    sleep 1
  done
  return "$rc"
}

status() { demo_banner; rc=0; report || rc=$?; connectors_line; quic_cert_line; return "$rc"; }

stt_log() {
  if [ -f "$OUT/stt.log" ]; then tail -n "$1" "$OUT/stt.log"; else echo "no Whisper log yet ($OUT/stt.log)"; fi
}

logs() {
  case "${1:-}" in
    "") compose logs --no-color; echo "== whisper"; stt_log 50 ;;
    whisper) stt_log 200 ;;
    *)
      case " $SERVICES " in *" $1 "*) ;;
        *) echo "unknown service: $1 ($SERVICES whisper)" >&2; exit 2 ;; esac
      compose logs --no-color "$1" ;;
  esac
}

# The studio profile (compose profile studio-assistant): its bearer token and audit key are made once, owner-only, git-ignored
# (.secrets/), mounted read-only. An existing token is kept, never rotated, never printed.
ensure_studio_secrets() {
  for name in token gateway_token; do  # the worker's bearer, and the console's (a different value: the studio refuses equal ones)
    f="$ROOT/.secrets/studio/$name"
    if [ ! -f "$f" ]; then
      mkdir -p -m 700 "$ROOT/.secrets/studio"
      t="$(openssl rand -hex 24)" || t=""
      [ "${#t}" -eq 48 ] || { echo "could not generate the studio $name (openssl failed)" >&2; exit 1; }
      (umask 077; printf '%s\n' "$t" > "$f.tmp") && mv "$f.tmp" "$f"
    fi
    chmod 600 "$f"
  done
  "$ROOT/.venv/bin/python" "$ROOT/scripts/audit_verify.py" keygen --key-dir "$ROOT/.secrets/audit/studio" --if-absent >/dev/null \
    || { echo "could not create the studio audit key" >&2; exit 1; }
  # the bundle MAC ring: the studio signs, call-state verifies. Its own folder, never an audit key. Made on every
  # up, studio profile or not, because call-state bind-mounts it.
  "$ROOT/.venv/bin/python" "$ROOT/scripts/audit_verify.py" keygen --key-dir "$ROOT/.secrets/studio/bundle-keys" --if-absent >/dev/null \
    || { echo "could not create the studio bundle key" >&2; exit 1; }
}

# Adds the next bundle key (k0002, ...). Both services bind-mount the folder, so nothing is recreated: the studio signs with
# the newest key from its next publish (at most 5 s), call-state reads the ring again at each bundle change. Delete an old
# key file only once a bundle signed by the new key is CURRENT. Prints the new key id only, never key bytes.
rotate_bundle_key() {
  ensure_studio_secrets
  "$ROOT/.venv/bin/python" "$ROOT/scripts/audit_verify.py" keygen --key-dir "$ROOT/.secrets/studio/bundle-keys" \
    || { echo "could not add a studio bundle key" >&2; exit 1; }
}

# STACK_DEMO=1 only: the HMAC key of the tool-call audit chain (agent writes, console verifies; compose.demo.yaml mounts it read-only). Made once, never printed.
ensure_tools_audit_key() {
  [ "${STACK_DEMO:-0}" = 1 ] || return 0
  "$ROOT/.venv/bin/python" "$ROOT/scripts/audit_verify.py" keygen --key-dir "$ROOT/.secrets/audit/tools" --if-absent >/dev/null \
    || { echo "could not create the tools audit key" >&2; exit 1; }
}

# The answers read token (knowledge GET /answers, the console's bearer): made once, owner-only, git-ignored, mounted into knowledge and
# console only. An existing token is kept, never rotated, never printed.
ensure_knowledge_read_token() {
  f="$ROOT/.secrets/knowledge/read_token"
  if [ ! -f "$f" ]; then
    mkdir -p -m 700 "$ROOT/.secrets/knowledge"
    t="$(openssl rand -hex 24)" || t=""
    [ "${#t}" -eq 48 ] || { echo "could not generate the knowledge read token (openssl failed)" >&2; exit 1; }
    (umask 077; printf '%s\n' "$t" > "$f.tmp") && mv "$f.tmp" "$f"
  fi
  chmod 600 "$f"
}

# The write token (knowledge /documents and POST /answers/{id}/review, the console's bearer): same rules as the read token, its own file.
ensure_knowledge_write_token() {
  f="$ROOT/.secrets/knowledge/write_token"
  if [ ! -f "$f" ]; then
    mkdir -p -m 700 "$ROOT/.secrets/knowledge"
    t="$(openssl rand -hex 24)" || t=""
    [ "${#t}" -eq 48 ] || { echo "could not generate the knowledge write token (openssl failed)" >&2; exit 1; }
    (umask 077; printf '%s\n' "$t" > "$f.tmp") && mv "$f.tmp" "$f"
  fi
  chmod 600 "$f"
}

# The bearer the grounding provider expects, mounted into knowledge only. Made once so compose can mount it; the owner gives
# the same value to the provider (or puts the provider's own value here). Same rules as the other knowledge tokens: kept, never printed.
ensure_knowledge_ground_token() {
  f="$ROOT/.secrets/knowledge/ground_token"
  if [ ! -f "$f" ]; then
    mkdir -p -m 700 "$ROOT/.secrets/knowledge"
    t="$(openssl rand -hex 24)" || t=""
    [ "${#t}" -eq 48 ] || { echo "could not generate the knowledge ground token (openssl failed)" >&2; exit 1; }
    (umask 077; printf '%s\n' "$t" > "$f.tmp") && mv "$f.tmp" "$f"
  fi
  chmod 600 "$f"
}

# The bearer knowledge writes documents to the grounding provider with (ingest). Never the read bearer: knowledge refuses two equal tokens. The owner
# gives the same value to the provider as its write token. Kept, never printed.
ensure_knowledge_ground_write_token() {
  f="$ROOT/.secrets/knowledge/ground_write_token"
  if [ ! -f "$f" ]; then
    mkdir -p -m 700 "$ROOT/.secrets/knowledge"
    t="$(openssl rand -hex 24)" || t=""
    [ "${#t}" -eq 48 ] || { echo "could not generate the knowledge ground write token (openssl failed)" >&2; exit 1; }
    (umask 077; printf '%s\n' "$t" > "$f.tmp") && mv "$f.tmp" "$f"
  fi
  chmod 600 "$f"
}

# A score-gated provider's two bearers (read, write), the same rules as the citetrail pair above. The owner gives the provider the same two values. Kept, never printed.
ensure_knowledge_provider_tokens() {
  for n in "$1_token" "$1_write_token"; do
    f="$ROOT/.secrets/knowledge/$n"
    if [ ! -f "$f" ]; then
      mkdir -p -m 700 "$ROOT/.secrets/knowledge"
      t="$(openssl rand -hex 24)" || t=""
      [ "${#t}" -eq 48 ] || { echo "could not generate the knowledge $n (openssl failed)" >&2; exit 1; }
      (umask 077; printf '%s\n' "$t" > "$f.tmp") && mv "$f.tmp" "$f"
    fi
    chmod 600 "$f"
  done
}
ensure_knowledge_citemind_tokens() { ensure_knowledge_provider_tokens citemind; }
# the write token is made ahead of citesearch ingest (v0.3+); v0.2 does not use it
ensure_knowledge_citesearch_tokens() { ensure_knowledge_provider_tokens citesearch; }

# The bank's own documents go to every grounding provider that takes documents, through the host's ingest client (docs/tech/ground-provider.md).
# Run by hand (scripts/stack.sh ingest-bank), not by `up`: the grounding provider may still ingest the bank folder itself, and two writers of one id would
# fight over its record. Counts only. Idempotent: a second run sends nothing.
ingest_bank() {
  case "$(service_line knowledge-1)" in running*) ;; *) return 0 ;; esac
  command podman exec ${KNOWLEDGE_SYNC_ALLOW_SUPERSEDE:+-e KNOWLEDGE_SYNC_ALLOW_SUPERSEDE="$KNOWLEDGE_SYNC_ALLOW_SUPERSEDE"} "$P-knowledge-1" python -m synapse.knowledge.sync.bank || echo "bank documents: not all reached a provider (counts above)" >&2
}

# Additive: starts only studio and studio-assistant beside a running stack. No host port (the compose files publish none).
# down removes containers: it runs only when the caller says so on purpose
confirm_destroy() {
  [ "${STACK_CONFIRM_DESTROY:-0}" = 1 ] || { echo "refusing '$1': it removes containers. Re-run with STACK_CONFIRM_DESTROY=1 to confirm" >&2; exit 2; }
}

studio() {
  placeholders_for_missing
  [ "${STACK_MTLS:-0}" = 1 ] && mtls_prepare
  ensure_studio_secrets
  compose --profile studio-assistant up -d --no-deps studio studio-assistant
}

# The stack with the operators' telemetry on: `up` with STACK_OTEL=1. A later `up` or
# `recreate` without STACK_OTEL=1 recreates the services without the collector's address (telemetry off again).
otel() {
  export STACK_OTEL=1
  mkdir -p "$OUT/otel"
  # a healthy stack stops `up` at "stack already up", which starts nothing: there, start the otel services that are missing (never
  # recreating one: grafana-tls shares grafana's network namespace) and recreate each running service the collector's address reaches
  # (every compose.otel.yaml service, and the mcp-apps services that read STACK_OTEL_ENDPOINT)
  if [ $# -eq 0 ] && report >/dev/null 2>&1; then
    # the gates `up` runs before it starts an image: owner approval, and the pinned images present (compose must never pull one)
    [ "${STACK_MTLS:-0}" = 1 ] && mtls_prepare
    "$ROOT/.venv/bin/python" "$ROOT/scripts/verify_manifest.py" approved || { echo "manifest: unapproved entries" >&2; exit 1; }
    refs="$("$ROOT/.venv/bin/python" "$ROOT/scripts/verify_manifest.py" refs "$ROOT/deploy/compose.yaml")" || { echo "manifest: cannot list the pinned images" >&2; exit 1; }
    for ref in $refs; do
      command podman image exists "$ref" || { echo "image $ref is missing: run STACK_OTEL=1 scripts/setup.sh" >&2; exit 1; }
    done
    compose up -d --no-deps --no-recreate --wait otel-collector prometheus grafana $([ "${STACK_MTLS:-0}" = 1 ] && echo grafana-tls) \
      || { echo "otel: compose up failed; see: scripts/stack.sh logs" >&2; exit 1; }
    targets=""
    for s in $(sed -n '/^services:/,/^[a-z]/s/^  \([a-z][a-z-]*\):.*$/\1/p' "$ROOT/deploy/compose.otel.yaml") \
      $([ "${STACK_MCP:-0}" = 1 ] && [ "${STACK_MTLS:-0}" = 1 ] && awk '/^  [a-z][a-z-]*:/ { s = $1; sub(":", "", s) } /STACK_OTEL_ENDPOINT/ { print s }' "$ROOT/deploy/compose.mcp-apps.yaml" | sort -u); do
      command podman container exists "$P-$s-1" && targets="$targets $s"
    done
    recreate $targets
  else
    up "$@"
  fi
}

# Call-state's Postgres (profile callstate-pg, deploy/compose.yaml): start it beside a running stack, then create or re-sync its role
# and database (scripts/callstate_pg.sh bootstrap). Additive: nothing else is started or recreated. Call-state connects to it only
# with deploy/compose.callstate-pg.yaml layered.
callstate_pg() {
  ensure_env  # every credential file, the two Postgres passwords included
  [ "${STACK_MTLS:-0}" = 1 ] && mtls_prepare
  compose --profile callstate-pg up -d --no-deps --wait callstate-postgres
  sh "$ROOT/scripts/callstate_pg.sh" bootstrap
}

# Create every missing secret, start nothing. The pepper is forced on (it is demo-only in `up`) so init always makes it.
ensure_secrets() {
  ensure_env; ensure_audit_key; ensure_staff_token; ensure_studio_secrets; ensure_knowledge_read_token; ensure_knowledge_write_token; ensure_knowledge_ground_token; ensure_knowledge_ground_write_token; ensure_knowledge_citemind_tokens; ensure_knowledge_citesearch_tokens; ensure_flows_lock
  STACK_DEMO=1 ensure_demo_pepper
  STACK_DEMO=1 ensure_tools_audit_key
  echo "ensure-secrets ok"
}

# "parent sidecar" per service with network_mode: service:<parent>, from every compose file (layered or not)
netns_sharers() {
  awk '/^services:/ { in_s = 1; next } /^[^ #]/ { in_s = 0 } in_s && /^  [a-z][a-z-]*:/ { svc = $1; sub(":", "", svc) }
    in_s && /^    network_mode:/ { v = $0; gsub(/["'"'"' ]/, "", v); sub(/^network_mode:/, "", v); if (v ~ /^service:/) print substr(v, 9), svc }' \
    "$ROOT"/deploy/compose*.yaml
}

# Additive: only `up -d --no-deps --force-recreate` on the named services, so new secret files and env values reach them.
# Two exceptions: console under STACK_CONSOLE_TLS=1 and livekit under STACK_MTLS=1 first have their stateless sidecar (console-tls, livekit-tls)
# removed by name, then both are created, parent first (restart_langfuse.sh's order; a restart would not do here, since podman cannot replace
# a parent its sidecar holds). LiveKit signalling is down between the removal and the sidecar's creation: seconds.
# Any compose service name works ($SERVICES omits observer, which `up` starts too). The caller's STACK_DEMO, STACK_MTLS and STUDIO_USE_ANT_LOGIN pick the overlays.
recreate() {
  [ $# -gt 0 ] || usage
  tts_mlx_manifest_gate
  tts_mlx_spacy_gate
  # the base file plus the overlays the caller's env layers (the same conditions as compose); livekit-tls and langfuse-tls are always named
  # because rotate's fallback line lists livekit-tls without an overlay
  layered=""
  for f in compose.yaml \
    $([ "${STACK_MTLS:-0}" = 1 ] && echo compose.mtls.yaml) \
    $([ "${STACK_MCP:-0}" = 1 ] && [ "${STACK_MTLS:-0}" = 1 ] && echo compose.mcp-apps.yaml) \
    $([ "${STACK_DEMO:-0}" = 1 ] && echo compose.demo.yaml) \
    $([ "${STACK_DEMO:-0}" = 1 ] && [ "${STACK_MTLS:-0}" = 1 ] && echo compose.demo-mtls.yaml) \
    $([ "${STACK_QUIC:-0}" = 1 ] && [ "${STACK_MTLS:-0}" = 1 ] && echo compose.quic.yaml) \
    $([ "${STACK_DEMO:-0}" = 1 ] && [ "${STUDIO_USE_ANT_LOGIN:-0}" = 1 ] && echo compose.studio-ant-login.yaml) \
    $([ "${SYNAPSE_MODEL_PROFILE:-cloud}" = local ] && echo compose.local-models.yaml); do
    layered="$layered $(sed -n '/^services:/,/^[a-z]/s/^  \([a-z][a-z-]*\):$/\1/p' "$ROOT/deploy/$f" | tr '\n' ' ')"
  done
  known=" livekit-tls langfuse-tls$layered"
  # console-tls stays out of $layered: without the flag console is refused only while the sidecar container exists
  if [ "${STACK_CONSOLE_TLS:-0}" = 1 ]; then known="$known console-tls "; fi
  prof=""; list=""
  for s in "$@"; do
    [ -n "$(printf %s "$s" | tr -d ' \t')" ] || { echo "recreate: empty service name; nothing done" >&2; exit 2; }
    case " $known " in *" $s "*) ;; *) echo "recreate: unknown service '$s'; nothing done" >&2; echo "accepted: $known" >&2; exit 2 ;; esac
    case "$s" in studio | studio-assistant) prof=1 ;; esac
    list="$list $s"
  done
  # knowledge exits at start without a usable grounding file and mutual TLS: refuse here instead of leaving it crash-looping
  case " $list " in *" knowledge "*) ground_check ;; esac
  # as in up: recreating call-state or a worker onto a newer image alone would leave the others on older code
  case " $list " in *" callstate "* | *" console "* | *" memory "* | *" agent "* | *" observer "*)
    app_image_ids
    if app_image_stale "$have" "$want"; then
      stale_image_refusal
      exit 1
    fi ;;
  esac
  # read-only pre-flight, before any file or container changes: orphans warn, a netns parent with its sidecar refuses
  ps_ok=1; names="$(command podman ps -a --format '{{.Names}}' 2>/dev/null)" || ps_ok=""
  [ -n "$names" ] || ps_ok=""
  for s in $list; do
    printf '%s\n' "$names" | grep -E "^[0-9a-f]+_synapse-$s-[0-9]+\$" | while read -r o; do
      echo "warning: orphan container $o (a failed recreate's leftover); not removed, ask the owner" >&2
    done
  done
  # console-tls and livekit-tls are the sidecars this command handles itself (stateless, ours): under their flag, recreating the parent
  # removes the sidecar first and creates it again after. Every other netns parent in the list is still refused, before anything is removed.
  tls=""; down_what=""
  case " $list " in *" console "*) if [ "${STACK_CONSOLE_TLS:-0}" = 1 ]; then tls="console-tls"; down_what="https://console.localhost:8943"; fi ;; esac
  case " $list " in *" livekit "*) if [ "${STACK_MTLS:-0}" = 1 ]; then tls="$tls livekit-tls"; down_what="$down_what LiveKit signalling"; fi ;; esac
  tls="${tls# }"; down_what="${down_what# }"
  netns_sharers | while read -r parent side; do
    case " $list " in *" $parent "*) ;; *) continue ;; esac
    case " $tls " in *" $side "*) [ -n "$ps_ok" ] && continue ;; esac
    # podman refuses because the sidecar container exists, so a sidecar left from an earlier mTLS up counts too
    case " $layered " in *" $side "*) ;; *)
      # console-tls is opt-in: without its flag an unreadable list does not block console (a listed sidecar is still refused below)
      [ -z "$ps_ok" ] && [ "$side" = console-tls ] && [ "${STACK_CONSOLE_TLS:-0}" != 1 ] && continue
      if [ -z "$ps_ok" ]; then  # fail closed: without a container list a leftover sidecar cannot be ruled out
        echo "recreate: podman ps -a gave no container list, so whether $side (shares $parent's network namespace) exists is unknown. Nothing done." >&2
        exit 2
      fi
      printf '%s\n' "$names" | grep -qx "synapse-$side-1" || continue ;;
    esac
    echo "recreate: $side shares $parent's network namespace (network_mode: service:$parent). Podman cannot remove $parent while $side exists," >&2
    echo "so compose would stop $parent and then fail, leaving it down and an orphan container behind. Nothing done." >&2
    if [ "$side" = console-tls ]; then
      echo "Re-run with STACK_MTLS=1 STACK_CONSOLE_TLS=1 (and the stack's other flags): recreate then handles $side itself." >&2
    elif [ "$side" = livekit-tls ]; then
      echo "Re-run with STACK_MTLS=1 (and the stack's other flags): recreate then handles $side itself." >&2
    else
      echo "Recreating $side alone is fine. Recreating $parent needs an owner window: the archived secrets rollout runbook." >&2
    fi
    exit 2
  done || exit 2
  [ "${RECREATE_PRECHECK:-}" = 1 ] && { echo "precheck ok: recreate $list would not be refused"; exit 0; }
  placeholders_for_missing
  [ -f "$ENV_FILE" ] && ensure_secret_files  # compose mounts these files; a rotation's new LiveKit secret re-derives livekit/keys here
  ensure_demo_pepper  # demo only: the pepper file and voiceprint folder compose.demo.yaml mounts
  ensure_tools_audit_key  # demo only: the key folder compose.demo.yaml mounts
  ensure_staff_token; ensure_studio_secrets; ensure_knowledge_read_token; ensure_knowledge_write_token; ensure_knowledge_ground_token; ensure_knowledge_ground_write_token; ensure_knowledge_citemind_tokens; ensure_knowledge_citesearch_tokens  # compose mounts these files
  export SYNAPSE_TEST_POSTURE=  # as in up
  console_trace_url
  set -- $list
  if [ -z "$tls" ]; then recreate_up "$@"; return; fi
  # the sidecars come last, on their own, so they join the new parents' network namespaces
  for s in "$@"; do shift; case " $tls " in *" $s "*) ;; *) set -- "$@" "$s" ;; esac; done
  for side in $tls; do
    if printf '%s\n' "$names" | grep -qx "synapse-$side-1"; then
      command podman rm -f "synapse-$side-1" >/dev/null || { echo "recreate: could not remove synapse-$side-1; nothing was recreated" >&2; exit 1; }
    fi
  done
  recreate_up "$@" || { echo "recreate: failed with $tls removed, so $down_what is down. Fix the error above and run the same recreate again." >&2; exit 1; }
  # shellcheck disable=SC2086
  recreate_up $tls || { echo "recreate: $* done, but $tls was not created, so $down_what is down. Run: stack.sh recreate $tls (same flags)." >&2; exit 1; }
}

recreate_up() {  # $prof is set by recreate
  if [ -n "$prof" ]; then compose --profile studio-assistant up -d --no-deps --force-recreate "$@"; else compose up -d --no-deps --force-recreate "$@"; fi
}

usage() {
  echo "usage: $0 up [--test] | down | status | logs [service] | ingest-bank | studio | callstate-pg | otel | ensure-secrets | secrets-check | recreate SERVICE... | precheck SERVICE... | rotate-bundle-key" >&2
  echo "note: STACK_DEMO=1 layers compose.demo.yaml (demo accounts, /demo/simulator). A later compose up/recreate WITHOUT STACK_DEMO=1 drops the overlay and recreates containers without SYNAPSE_DEMO_SEED, so demo accounts and /demo/simulator stop working." >&2
  echo "note: STACK_QUIC=1 (opt in, needs mTLS and the forks; strict 0/1, remembered in results/stack/choice.STACK_QUIC) joins calls over QUIC: docs/ref-quic-mode.md. Default: stock LiveKit over WebRTC." >&2
  echo "note: down keeps every volume; down -v is refused. scripts/scratch_reset wipes app state; only its --langfuse (typed WIPE-ALL-TENANTS) deletes the Langfuse volumes shared with other tenants." >&2
  echo "warning: 'podman volume prune' (or a compose volume wipe) removes the volumes of every STOPPED stack, including the Langfuse traces of all tenants. Do not run it." >&2
  exit 64
}

# The store backend and flow engine are one persisted choice: the STORE_BACKEND and FLOW_EXEC lines of .env. Absent: Postgres and
# the graph engine (the callstate-postgres service starts with the stack). The opt-out is STORE_BACKEND=sqlite, which with no
# FLOW_EXEC line means the machine. Every up, recreate and rotate reads them, so none can put call-state back on the old file by
# omission. A shell value that says otherwise is refused: it would last for one run only.
persisted_choice() {
  for k in STORE_BACKEND FLOW_EXEC; do
    v="$(env_line_value "$k")"
    if ! grep -q "^$k=" "$ENV_FILE" 2>/dev/null; then  # absent: the default; the graph engine only runs on Postgres
      case "$k" in STORE_BACKEND) v=postgres ;; *) [ "$STORE_BACKEND" = postgres ] && v=graph || v= ;; esac
    elif [ "$k" = STORE_BACKEND ]; then v="${v:-sqlite}"; fi
    case "$k" in STORE_BACKEND) s="${STORE_BACKEND-}" ;; *) s="${FLOW_EXEC-}" ;; esac
    [ -z "$s" ] || [ "$s" = "$v" ] || { echo "$k=$s in this shell, but .env says '${v}': set it in .env (the persisted choice) or unset it; nothing started" >&2; exit 1; }
    export "$k=$v"
  done
  case "$STORE_BACKEND" in sqlite | postgres) ;; *) echo "STORE_BACKEND in .env must be sqlite or postgres; nothing started" >&2; exit 1 ;; esac
  case "$FLOW_EXEC" in "" | machine | graph) ;; *) echo "FLOW_EXEC in .env must be machine or graph; nothing started" >&2; exit 1 ;; esac
  [ "$FLOW_EXEC" != graph ] || [ "$STORE_BACKEND" = postgres ] || { echo "FLOW_EXEC=graph needs STORE_BACKEND=postgres in .env; nothing started" >&2; exit 1; }
  [ "$STORE_BACKEND" != postgres ] || SERVICES="$SERVICES callstate-postgres"
}
persisted_choice

cmd="${1:-}"
[ $# -gt 0 ] && shift
case "$cmd" in
  up) up "$@" ;;
  down) confirm_destroy down; placeholders_for_missing; ensure_staff_token; ensure_studio_secrets; ensure_knowledge_read_token; ensure_knowledge_write_token; ensure_knowledge_ground_token; ensure_knowledge_ground_write_token; ensure_knowledge_citemind_tokens; ensure_knowledge_citesearch_tokens; down "$@" ;;
  reset) echo "reset moved: scripts/scratch_reset --dry-run lists what it wipes; --confirm scratch-reset runs it" >&2; exit 64 ;;
  status) status ;;
  studio) studio ;;
  callstate-pg) callstate_pg ;;
  otel) otel "$@" ;;
  ensure-secrets) export SYNAPSE_REFUSE_RC=3; ensure_secrets ;;
  secrets-check) secrets_check ;;
  rotate-bundle-key) rotate_bundle_key ;;
  ingest-bank) ingest_bank ;;
  recreate) recreate "$@" ;;
  precheck) RECREATE_PRECHECK=1 recreate "$@" ;;  # recreate's refusals only, nothing written or started (rotate runs it before writing)
  logs) placeholders_for_missing; ensure_staff_token; ensure_studio_secrets; ensure_knowledge_read_token; ensure_knowledge_write_token; ensure_knowledge_ground_token; ensure_knowledge_ground_write_token; ensure_knowledge_citemind_tokens; ensure_knowledge_citesearch_tokens; logs "$@" ;;
  *) usage ;;
esac
