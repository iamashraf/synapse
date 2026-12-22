# Models

Synapse runs on Claude by default or entirely on local Ollama models. The first half covers provider entries, roles and budgets. [Local profile](#local-profile) covers the all-local setup.

Synapse calls a model in several places, called roles. Each role names a provider entry in `deploy/providers.toml`. By default every role uses Claude through the `ant auth login` profile and no key is stored.

A new entry is checked at start-up. A role is refused if its entry lacks a needed capability, a key file, an approved network route or a passing prompt gate. Nothing falls back to a weaker mode.

## Provider entry fields

| Field | Meaning |
|---|---|
| `kind` | `anthropic-login`, `anthropic-key`, `openai` or `openai-compatible` |
| `model` | Model id sent on every request |
| `base_url` | Server URL. Needed for `openai-compatible`. No user info, query or fragment |
| `secret_file` | Path to a mode-600 key file. Never an env variable |
| `capabilities` | `streaming`, `tools`, `forced_tool`, `usage`, `token_count`, `caching`, `context_window`. A compatible server gets no defaults |
| `prices` | `"builtin"`, `"free"` or per-million-token numbers with the date |
| `timeout_s`, `connect_timeout_s`, `retries` | Request limits. A role's own value wins |
| `data_leaves_machine` | Derived from the host. A declared `true` wins. A declared `false` on a remote host is ignored |
| `check_on_start` | Ping `GET /models` when a call starts. Default on, except `anthropic-login` |

A role binds to an entry with `[roles."<role>"] provider = "<entry>"`. It may add `fallback = [...]` and its own limits. `voice.<agent>` overrides `voice`, which overrides `default`.

| Role key | Values | Meaning |
|---|---|---|
| `thinking` | `default`, `disabled` | Anthropic kinds only. `disabled` needs a model that accepts it |
| `effort` | `low`, `medium`, `high` | Anthropic kinds only |
| `caching` | `static` (default), `history`, `turns` | Where the cache marks go. `history` also marks the last assistant message. `turns` marks the admin's newest message. Needs an entry with ephemeral caching |

## Roles

| Role | Sees caller speech | Needs |
|---|---|---|
| `voice` | yes | streaming, tools, usage |
| `summariser`, `memory.extract` | yes | usage |
| `observer`, `supervisor` | yes | forced_tool, usage |
| `eval.judge`, `builder` | no | forced_tool, usage |
| `simcaller`, `optimiser` | no | usage |

`claude-sonnet-5-5` cannot force a tool, so `eval.judge` refuses it unless its entry sets `forced_tool_via = "auto"`. The one tool then goes with choice auto, and the judge's schema check refuses a reply without exactly one call. The shipped `claude-judge` entry does this. `voice` needs no such setting.

## Example: local Ollama

To move every role to Ollama at once, use the local profile ([Local profile](#local-profile)). To move one role:

1. Start the server on the host with a context window you chose: `OLLAMA_CONTEXT_LENGTH=32768 ollama serve`.
2. Add the entry and bind one role:

```toml
[providers.ollama-local]
kind = "openai-compatible"
model = "llama3.1"
base_url = "http://127.0.0.1:11434/v1"  # the host loopback; the model relay carries it from inside the stack
prices = "free"
forced_tool_via = "response_format"  # Ollama /v1 has no tool_choice: a forced tool goes as a JSON-schema reply
capabilities = { streaming = true, tools = true, usage = "exact", token_count = "probe", context_window = 32768 }

[roles."observer.quality"]
provider = "ollama-local"
```

3. Run the stack with `deploy/compose.local-models.yaml`. Its `model-relay` service is the only route to Ollama, and it forwards chat and model-list calls only.
4. Probe the server: `python -m synapse.providers probe ollama-local`. It tests each declared capability and the real context size.
5. Gate the prompt: `python -m synapse.evals.regate quality --provider ollama-local --held-out pass --red-team pass`.
6. Check: `python -m synapse.providers status` and `python -m synapse.providers check --stack`. The stack check reads `deploy/compose.yaml` only. It does not see the overlays `stack.sh` adds or `providers.local.toml`.

## Example: the OpenAI API

1. Put the key in a file outside the repository: `chmod 600 ~/keys/openai`. Mount it into the `agent` service. Never use an env variable.
2. Add the entry:

```toml
[providers.openai-main]
kind = "openai"
model = "<model id>"
secret_file = "/run/secrets/openai"
prices = { input = 0.0, output = 0.0 }  # fill in from the provider's price page, note the date
```

3. Add `api.openai.com:443` to `EGRESS_ALLOW`. Nothing adds it for you.
4. Bind a role, then run `status`, `check --stack` and `regate` as above.

## Prompts are gated per model

A prompt version approved on one model is not active on another. Until `regate` passes, `status` shows `v005 NOT GATED FOR <model>` and the role is refused. Only agents with a registry prompt (the observers) are gated this way. The studio's agent eval gates studio agents.

To try a model first, set `SYNAPSE_UNGATED_AGENTS=quality` in the shell that starts the worker. The row then reads `UNGATED (override)` and every start logs it. Only the environment is read.

## Switch a role back

Delete its `[roles."<role>"]` block. It returns to the default entry. Restart the worker.

## Speech voices

`[speech]` sets the text-to-speech model name and the voices calls are spoken in. A call takes one voice by its id. Defaults: `model = "kokoro"`, `voices = ["af_heart", "am_liam"]`. `TTS_MODEL` still overrides the model, and `SPEECH_VOICE` still forces one of the listed voices. A new voice also needs a recorded `workers/audio/tts_down_<voice>.wav`, or the worker refuses to start. Restart the worker after a change.

## Budgets

Every model request emits one usage event. With `USAGE_DB` set to a SQLite file, events are kept for 180 days and the `[budgets.<name>]` tables cap spend. Each budget has:

- `cap_usd`
- `period`: `lifetime` or a UTC `day`
- selectors: `mode` (`live` or `sandbox`), `roles` (a role or its parent; none means every role) and `cloud_only` (default true, so a local model is never capped)

Rules:

- A sandbox request on a capped budget reserves its worst-case cost first. It is refused with `BudgetExceeded` when that would pass the cap, or when the ledger cannot be read. The caller never sends it.
- A request that times out counts at the estimate. A request that fails before it was sent releases its hold.
- A live request (the observers) never waits on the file. It reads a status refreshed every 10 seconds. A voice turn is in no budget and is never refused for money.
- `SPEND_ENFORCE` is `on` (default: refuse, fail closed), `shadow` (log what would be refused, send) or `off` (no budget check, events still kept).
- Raising `cap_usd` in the file is the audited top-up: the next start writes a `budget_changes` row with the old and new cap.

Check spend. The ledger is the `synapse_usage` volume, SQLite with a WAL, so read a copy:

```sh
podman run --rm --network none --read-only --tmpfs /tmp -v synapse_usage:/u:ro localhost/synapse-app:latest sh -c \
  'cp /u/usage.db* /tmp/ && python -c "import sqlite3; print(list(sqlite3.connect(\"/tmp/usage.db\").execute(\"select key, spent_micro/1e6, cap_micro/1e6 from budgets\")))"'
```

It prints each budget with dollars spent and the cap. A studio agent gate counts under `dev_cloud`, the studio assistant under `assistant`. The console's Cost page (`/cost`) shows live call spend only.

## Data leaving the machine

`status` shows `data leaves machine: yes` for every entry whose host is not loopback or the host gateway. The worker logs one line per role at start, with entry, kind and model. It never logs a URL, path or key.

Set `remote_for_caller_content = "forbid"` under `[policy]` to refuse every role that sees caller speech on such an entry. The default is `"allow"`.

## Error bodies

A provider's error body can quote caller speech. Synapse blanks it where it arrives, for every provider kind. Logs, traces and error messages keep the status code and error type only.

## Local profile

`deploy/local-models.toml` lists the Ollama models Synapse uses when every agent runs on this machine. `scripts/ollama_models.sh` reads it and pulls what is missing, so any Mac with Ollama gets the same set with one command.

### Manifest

One `[[model]]` block per role:

| Role | Model | Tier | Size | Why |
|---|---|---|---|---|
| summariser | `qwen3:1.7b` | T1 | 1.4 GB | summaries, memory extract, sentiment |
| escalate-t1 | `qwen3:4b` | T1+ | 2.5 GB | next step if the 1.7b fails schema checks |
| voice | `llama3.1:8b` | T2 | 4.9 GB | voice, guardrail, quality; no thinking |
| builder | `gpt-oss:20b` | T3 | 13 GB | builder and judge, batch only |

Memory embeddings and the knowledge token count stay on the bge-small ONNX model, not Ollama.

### Commands

```sh
scripts/ollama_models.sh list              # manifest vs installed
scripts/ollama_models.sh check             # exit 1 if a required model is missing
scripts/ollama_models.sh pull              # pull only missing models
scripts/ollama_models.sh pull --dry-run --role voice
scripts/ollama_smoke.sh                    # chat, tool, schema, thinking-off, one model at a time
```

Other options: `--host <host:port>` (sets `OLLAMA_HOST`) and `--require` (fail instead of exit 0 when Ollama is absent). `OLLAMA_HEADROOM_GB` (default 20) is the free disk kept after each pull. The scripts only add models.

### Thinking off

Over `/v1`, send `reasoning_effort: "none"` for qwen3. A `/no_think` prefix does not work. `gpt-oss` cannot turn thinking off; use `low`.

### The profile switch

`SYNAPSE_MODEL_PROFILE` picks where every model call goes. Unset or `cloud` keeps `deploy/providers.toml` (Claude). `local` uses `deploy/providers.local.toml` (Ollama on this Mac), and `stack.sh` layers `deploy/compose.local-models.yaml` last.

```sh
STACK_MTLS=1 SYNAPSE_MODEL_PROFILE=local scripts/stack.sh up
```

The local file sets `[policy] profile = "local"`. Every load of it then refuses any entry that is Anthropic, OpenAI or off this machine, bound to a role or not. A container told `local` but given the cloud file refuses to start. There is no cloud fallback: a local model that is down refuses its role with the fixed line.

The agent, observer and studio mount the same config file and probe records read-only. A host edit reaches all of them on restart, so the studio's gates (`judge_differs`, the red team rerun) compare the models calls run on. To confirm the studio reads the file you edited, compare the sha256 in the studio's `/healthz` with the sha from `python -m synapse.providers check --stack`.

### Roles under the local profile

`deploy/providers.local.toml` binds every role. Voice, simcaller, observer and supervisor use `ollama-t2`; summariser and memory.extract use `ollama-t1`; eval.judge uses `ollama-t3-judge`; optimiser and builder use `ollama-t3`. The builder is refused for now.

The judge is a stronger tier than the agents on both profiles: Sonnet over Haiku on cloud, `gpt-oss:20b` over `llama3.1:8b` on local. On local it is batch only, so run judge jobs with the stack quiet.

### Context window

Ollama `/v1` takes no per-request context size. The server sets one window for every model, and a longer prompt may be cut from the front, system text first (not verified here). Start Ollama with the window the entries declare:

```sh
OLLAMA_CONTEXT_LENGTH=16384 ollama serve
```

- The start-up check refuses a voice role on an `openai-compatible` entry that declares no `context_window`.
- A declared window must pass its probe check: it sends about three quarters of the window and fails when the server counts less than half.
- Changing the value makes old probe records stale. Probe each entry again.

Ollama `/v1` has no `tool_choice`, so entries set `forced_tool_via` (`response_format` sends the tool's schema as a JSON-schema reply). The caller's own schema check still refuses a bad reply. Set `reasoning_effort` (`none`, `low`, `medium`, `high`) per entry too.

A role may set `escalate = "<entry>"`: one retry on that entry after a reply fails its schema, logged as `llm_escalate`. Voice roles cannot set it. Only the observer has it wired.

### The network

The compose override moves `agent`, `observer` and `studio-assistant` to the `offline` network only and replaces the `ant` login mount with an empty folder. Their one way out is `model-relay` (`synapse.egress`, no allow-list):

- Port 11434: HTTP to host Ollama. Only `POST /v1/chat/completions` and `GET /v1/models` pass, one request per connection, with `Host` set to the target. Pull, delete, create and push get 403.
- Port 8711: plain TCP to host Whisper, for the agent's speech-to-text.

The providers file keeps the host's address (`127.0.0.1:11434`). Inside the stack `SYNAPSE_MODEL_RELAY=model-relay` swaps that host for the relay. Host jobs and containers read one file, so a probe record made on the host is valid in both.

Known gaps:

- Ollama has no auth. Any process on the Mac, or a container on a network with a route to the host, can still call its pull and delete routes directly. Only a host-side listener in front of Ollama closes that.
- The Ollama hop is plain HTTP, also under `STACK_MTLS=1`, because Ollama has no TLS. It carries the observers' masked lines and the agent's prompts over the `offline` network to the relay, then to the host.
- Under `STACK_MTLS=1`, `stack.sh` also layers `compose.local-models-mtls.yaml`. The agent's speech-to-text then runs mTLS end to end through the relay's TCP forward. The relay's name is not on Whisper's certificate, so the agent checks it for its `egress` name (`STT_SERVER_NAME`), as the console does.
- Chat completions can load any installed model by name, including large ones. That costs memory, not data.

### What degrades

- The studio assistant runs on the builder role's entry (`ollama-t3`), 13 GB and slow. It refuses every ask with its outage line until that entry is probed.
- Voice agents carry their own prompt and are not in `prompts/registry.json`. No start-up prompt gate or `regate` covers them, so the local profile does not refuse them.
- Cold loads take seconds. `qwen3:1.7b` took about 3 s for its first summary, close to the 3.5 s summary timeout. Warm the models before calls.
- Each observer resolves its own `observer.<name>` binding (`guardrail`, `sentiment`, `quality`, `reviewer`), falling back to `roles.observer` (`ollama-t2`).
- Observers write only under `STACK_MTLS=1`, in both profiles: their identity is their client certificate. Without mTLS, call-state refuses their writes (403). After the first refusal they call no model, and each call's Explain shows them as not running.
- No spend cap under `local`: the models are free, and a budget with `cloud_only` (the default) never counts them.
- Observer escalation is off in the file: to `gpt-oss:20b` it would load 13 GB during a call and delay the guard verdict.

### How to verify

1. `SYNAPSE_MODEL_PROFILE=local .venv/bin/python -m synapse.providers status`: every role shows an `ollama-*` entry and "data leaves machine: no".
2. Probe each entry once, one model at a time, and unload after: `SYNAPSE_MODEL_PROFILE=local .venv/bin/python -m synapse.providers probe ollama-t2` (then `ollama-t1`, `ollama-t3`, `ollama-t3-judge`).
3. `command podman inspect synapse-agent-1 --format '{{json .NetworkSettings.Networks}}'` lists `offline` only.
4. In Langfuse, the call's generations name only `qwen3:*`, `llama3.1:*` or `gpt-oss:*`, with `synapse.provider = ollama-*` and cost 0.
5. `command podman logs synapse-model-relay-1` shows `egress` lines with target `host.containers.internal:11434` or `:8711` only, with byte counts.
