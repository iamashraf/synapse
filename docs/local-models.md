# Local models

`deploy/local-models.toml` lists the Ollama models Synapse uses when every agent runs on this machine. `scripts/ollama_models.sh` reads it and pulls what is missing, so any Mac with Ollama gets the same set with one command.

## Manifest

One `[[model]]` block per role:

| Role | Model | Tier | Size | Why |
|---|---|---|---|---|
| summariser | `qwen3:1.7b` | T1 | 1.4 GB | summaries, memory extract, sentiment |
| escalate-t1 | `qwen3:4b` | T1+ | 2.5 GB | next step if the 1.7b fails schema checks |
| voice | `llama3.1:8b` | T2 | 4.9 GB | voice, guardrail, quality; no thinking |
| builder | `gpt-oss:20b` | T3 | 13 GB | builder and judge, batch only |

Embeddings stay on the bge-small ONNX model, not Ollama.

## Commands

```sh
scripts/ollama_models.sh list              # manifest vs installed
scripts/ollama_models.sh check             # exit 1 if a required model is missing
scripts/ollama_models.sh pull              # pull only missing models
scripts/ollama_models.sh pull --dry-run --role voice
scripts/ollama_smoke.sh                    # chat, tool, schema, thinking-off, one model at a time
```

Other options: `--host <host:port>` (sets `OLLAMA_HOST`) and `--require` (fail instead of exit 0 when Ollama is absent). `OLLAMA_HEADROOM_GB` (default 20) is the free disk kept after each pull. The scripts only add models.

## Thinking off

Over `/v1`, send `reasoning_effort: "none"` for qwen3. A `/no_think` prefix does not work. `gpt-oss` cannot turn thinking off; use `low`.

## The profile switch

`SYNAPSE_MODEL_PROFILE` picks where every model call goes. Unset or `cloud` keeps `deploy/providers.toml` (Claude). `local` uses `deploy/providers.local.toml` (Ollama on this Mac), and `stack.sh` layers `deploy/compose.local-models.yaml` last.

```sh
SYNAPSE_MODEL_PROFILE=local scripts/stack.sh up
```

The local file sets `[policy] profile = "local"`. Every load of it then refuses any entry that is Anthropic, OpenAI or off this machine, bound to a role or not. A container told `local` but given the cloud file refuses to start. There is no cloud fallback: a local model that is down refuses its role with the fixed line.

The agent, observer and studio mount the same config file and probe records read-only. A host edit reaches all of them on restart, so the studio's gates (`judge_differs`, the red team rerun) compare the models calls run on. To confirm the studio reads the file you edited, compare the sha256 in the studio's `/healthz` with the sha from `python -m synapse.providers check --stack`.

## Roles under the local profile

`deploy/providers.local.toml` binds every role. Voice, simcaller, observer and supervisor use `ollama-t2`; summariser and memory.extract use `ollama-t1`; eval.judge uses `ollama-t3-judge`; optimiser and builder use `ollama-t3`. The builder is refused for now.

The judge is a stronger tier than the agents on both profiles: Sonnet over Haiku on cloud, `gpt-oss:20b` over `llama3.1:8b` on local. On local it is batch only, so run judge jobs with the stack quiet.

## Context window

Ollama `/v1` takes no per-request context size. The server sets one window for every model, and a longer prompt may be cut from the front, system text first (not verified here). Start Ollama with the window the entries declare:

```sh
OLLAMA_CONTEXT_LENGTH=16384 ollama serve
```

- The start-up check refuses a voice role on an `openai-compatible` entry that declares no `context_window`.
- A declared window must pass its probe check: it sends about three quarters of the window and fails when the server counts less than half.
- Changing the value makes old probe records stale. Probe each entry again.

Ollama `/v1` has no `tool_choice`, so entries set `forced_tool_via` (`response_format` sends the tool's schema as a JSON-schema reply). The caller's own schema check still refuses a bad reply. Set `reasoning_effort` (`none`, `low`, `medium`, `high`) per entry too.

A role may set `escalate = "<entry>"`: one retry on that entry after a reply fails its schema, logged as `llm_escalate`. Voice roles cannot set it. Only the observer has it wired.

## The network

The compose override moves `agent`, `observer` and `studio-assistant` to the `offline` network only and replaces the `ant` login mount with an empty folder. Their one way out is `model-relay` (`synapse.egress`, no allow-list):

- Port 11434: HTTP to host Ollama. Only `POST /v1/chat/completions` and `GET /v1/models` pass, one request per connection, with `Host` set to the target. Pull, delete, create and push get 403.
- Port 8711: plain TCP to host Whisper, for the agent's speech-to-text.

The providers file keeps the host's address (`127.0.0.1:11434`). Inside the stack `SYNAPSE_MODEL_RELAY=model-relay` swaps that host for the relay. Host jobs and containers read one file, so a probe record made on the host is valid in both.

Known gaps:

- Ollama has no auth. Any process on the Mac, or a container on a network with a route to the host, can still call its pull and delete routes directly. Only a host-side listener in front of Ollama closes that.
- The Ollama hop is plain HTTP, also under `STACK_MTLS=1`, because Ollama has no TLS. It carries the observers' masked lines and the agent's prompts over the `offline` network to the relay, then to the host.
- Under `STACK_MTLS=1`, `stack.sh` also layers `compose.local-models-mtls.yaml`. The agent's speech-to-text then runs mTLS end to end through the relay's TCP forward. The relay's name is not on Whisper's certificate, so the agent checks it for its `egress` name (`STT_SERVER_NAME`), as the console does.
- Chat completions can load any installed model by name, including large ones. That costs memory, not data.

## What degrades

- The studio assistant runs on the builder role's entry (`ollama-t3`), 13 GB and slow. It refuses every ask with its outage line until that entry is probed.
- Voice prompts are gated for Haiku only. The voice agents refuse to start until each prompt is regated on `ollama-t2`. `SYNAPSE_UNGATED_AGENTS` is not passed into the agent container today.
- Cold loads take seconds. `qwen3:1.7b` took about 3 s for its first summary, close to the 3.5 s summary timeout. Warm the models before calls.
- Each observer resolves its own `observer.<name>` binding (`guardrail`, `sentiment`, `quality`, `reviewer`), falling back to `roles.observer` (`ollama-t2`).
- Observers write only under `STACK_MTLS=1`, in both profiles: their identity is their client certificate. Without mTLS, call-state refuses their writes (403). After the first refusal they call no model, and each call's Explain shows them as not running.
- No spend cap under `local`: the models are free, and a budget with `cloud_only` (the default) never counts them.
- Observer escalation is off in the file: to `gpt-oss:20b` it would load 13 GB during a call and delay the guard verdict.

## How to verify

1. `SYNAPSE_MODEL_PROFILE=local .venv/bin/python -m synapse.providers status`: every role shows an `ollama-*` entry and "data leaves machine: no".
2. Probe each entry once, one model at a time, and unload after: `SYNAPSE_MODEL_PROFILE=local .venv/bin/python -m synapse.providers probe ollama-t2` (then `ollama-t1`, `ollama-t3`, `ollama-t3-judge`).
3. `command podman inspect synapse-agent-1 --format '{{json .NetworkSettings.Networks}}'` lists `offline` only.
4. In Langfuse, the call's generations name only `qwen3:*`, `llama3.1:*` or `gpt-oss:*`, with `synapse.provider = ollama-*` and cost 0.
5. `command podman logs synapse-model-relay-1` shows `egress` lines with target `host.containers.internal:11434` or `:8711` only, with byte counts.
