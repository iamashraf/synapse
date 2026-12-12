#!/bin/sh
# Smoke-test models over Ollama's OpenAI-compatible /v1, ONE AT A TIME.
# Usage: ollama_smoke.sh [--host H] [--role R] [model ...]   (default: models in the manifest)
# Needs curl and jq. Unloads each model it loaded after its test (keep_alive 0); one already in memory (Ollama /api/ps)
# stays, so a live stack is not evicted. Never deletes or stops anything, and never touches a model it was not asked to test.
set -eu

HERE=$(cd "$(dirname "$0")" && pwd)
MANIFEST=${MODELS_MANIFEST:-$HERE/../deploy/local-models.toml}
HOST=${OLLAMA_HOST:-127.0.0.1:11434}
role=; models=
while [ $# -gt 0 ]; do
  case $1 in
    --host) HOST=$2; shift ;;
    --role) role=$2; shift ;;
    *) models="$models $1" ;;
  esac
  shift
done
case $HOST in http*) ;; *) HOST=http://$HOST ;; esac
V1=$HOST/v1

command -v jq >/dev/null && command -v curl >/dev/null || { echo "need curl and jq" >&2; exit 1; }
curl -sf -m 5 "$HOST/api/version" >/dev/null || { echo "Ollama not answering at $HOST" >&2; exit 1; }
if [ -z "$models" ]; then
  models=$(awk -v r="$role" '/^role *=/{gsub(/[" ]|role=/,"");cur=$0} /^tag *=/{gsub(/[" ]|tag=/,"");if(r==""||r==cur)print}' "$MANIFEST")
fi

post() { curl -s -m 180 "$V1/chat/completions" -H 'Content-Type: application/json' -d "$1"; }
# models already loaded before this run: left loaded
was_loaded=$(curl -s -m 5 "$HOST/api/ps" | jq -r '.models[]?.name' 2>/dev/null || true)
unload() { printf '%s\n' "$was_loaded" | grep -qxF "$1" && return 0; curl -s -m 30 "$HOST/api/generate" -d "{\"model\":\"$1\",\"keep_alive\":0}" >/dev/null || true; }

printf '%-14s %-9s %-9s %-6s %-7s %s\n' MODEL FIRST_S TOTAL_S TOOL SCHEMA THINK_OFF
for m in $models; do
  # (a) chat: first byte of a streamed reply, then the total time.
  chat="{\"model\":\"$m\",\"stream\":true,\"messages\":[{\"role\":\"user\",\"content\":\"Say hello in five words.\"}]}"
  t=$(curl -s -m 180 -o /dev/null -w '%{time_starttransfer} %{time_total}' "$V1/chat/completions" \
    -H 'Content-Type: application/json' -d "$chat" || echo "0 0")
  first=${t% *}; total=${t#* }

  # (b) one tool, no tool_choice.
  tool=$(post "{\"model\":\"$m\",\"messages\":[{\"role\":\"user\",\"content\":\"What is the weather in Paris? Use the tool.\"}],\"tools\":[{\"type\":\"function\",\"function\":{\"name\":\"get_weather\",\"description\":\"Get weather for a city\",\"parameters\":{\"type\":\"object\",\"properties\":{\"city\":{\"type\":\"string\"}},\"required\":[\"city\"]}}}]}" \
    | jq -r 'if (.choices[0].message.tool_calls[0].function.name=="get_weather") and ((.choices[0].message.tool_calls[0].function.arguments|fromjson).city|ascii_downcase|contains("paris")) then "ok" else "FAIL" end' 2>/dev/null || echo FAIL)

  # (c) JSON schema via response_format.
  schema=$(post "{\"model\":\"$m\",\"messages\":[{\"role\":\"user\",\"content\":\"Sentiment of: I love this. Give label and score 0 to 1.\"}],\"response_format\":{\"type\":\"json_schema\",\"json_schema\":{\"name\":\"s\",\"strict\":true,\"schema\":{\"type\":\"object\",\"properties\":{\"label\":{\"type\":\"string\",\"enum\":[\"positive\",\"neutral\",\"negative\"]},\"score\":{\"type\":\"number\"}},\"required\":[\"label\",\"score\"]}}}}" \
    | jq -r 'try (.choices[0].message.content|fromjson|if (.label|IN("positive","neutral","negative")) and (.score|type=="number") then "ok" else "FAIL" end) catch "FAIL"' 2>/dev/null || echo FAIL)

  # (d) thinking off: reasoning_effort "none" on /v1. ok = no reasoning text and a non-empty answer (not arithmetic quality).
  think=$(post "{\"model\":\"$m\",\"reasoning_effort\":\"none\",\"max_tokens\":200,\"messages\":[{\"role\":\"user\",\"content\":\"What is 17 plus 25? Answer with the number only.\"}]}" \
    | jq -r 'if ((.choices[0].message.reasoning // "")=="") and ((.choices[0].message.content // "")|length>0) and ((.choices[0].message.content // "")|contains("<think>")|not) then "ok" else "on/FAIL" end' 2>/dev/null || echo FAIL)

  printf '%-14s %-9s %-9s %-6s %-7s %s\n' "$m" "$first" "$total" "$tool" "$schema" "$think"
  unload "$m"
done
