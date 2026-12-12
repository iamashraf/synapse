# Model providers

Synapse calls a model in several places, called roles. Each role names a provider entry in `deploy/providers.toml`. With no changes, every role uses Claude through the `ant auth login` profile and no key is stored.

A new entry is checked at start-up. A role whose entry lacks a capability it needs, a key file, an approved network route or a passing prompt gate is refused. Nothing falls back to a weaker mode.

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

## Roles

| Role | Sees caller speech | Needs |
|---|---|---|
| `voice` | yes | streaming, tools, usage |
| `summariser` | yes | usage |
| `observer`, `supervisor` | yes | forced_tool, usage |
| `eval.judge`, `builder` | no | forced_tool, usage |
| `simcaller`, `optimiser` | no | usage |

`claude-sonnet-5-5` cannot force a tool, so it is refused for `eval.judge` unless its entry sets `forced_tool_via = "auto"`: the one tool goes with choice auto and the judge's schema check refuses a reply without exactly one call. The shipped `claude-judge` entry does this. It is fine for `voice`.

## Example: local Ollama

To move every role to Ollama at once, use the local profile instead: [local-models.md](local-models.md).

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

3. Run the stack with `deploy/compose.local-models.yaml`. Its `model-relay` service is the only route to Ollama, and it forwards chat and model-list calls only. See [local-models.md](local-models.md).
4. Probe the server: `python -m synapse.providers probe ollama-local`. It tests each declared capability and the real context size.
5. Gate the prompt: `python -m synapse.evals.regate quality --provider ollama-local --held-out pass --red-team pass`.
6. Check the result: `python -m synapse.providers status` and `python -m synapse.providers check --stack`. The stack check reads `deploy/compose.yaml` only: it does not see the overlays `stack.sh` adds or `providers.local.toml`.

## Example: the OpenAI API

1. Put the key in a file outside the repository: `chmod 600 ~/keys/openai`. Mount it into the `agent` service. Never put it in an env variable.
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

A prompt version approved on one model is not active on another. Until `regate` passes, `status` shows `v005 NOT GATED FOR <model>` and the role is refused. Only agents with a registry prompt (the observers) are gated this way; a studio agent is gated by the studio's agent eval.

To try a model first, set `SYNAPSE_UNGATED_AGENTS=quality` in the shell that starts the worker. The row then reads `UNGATED (override)` and every start logs it. The setting is read from the environment only.

## What to expect from a small local model

- It may ignore a forced tool choice or send bad tool arguments. The probe tests this.
- It may cut the context below the declared window. The probe reports both numbers.
- It may be slower to the first word. The status table and the call traces show it.
- The gate measures quality. It does not make a weak model strong.

## Switch a role back

Delete its `[roles."<role>"]` block. It returns to the default entry. Restart the worker.

## Speech voices

`[speech]` sets the text-to-speech model name and the voices calls are spoken in. A call takes one voice by its id. The defaults are `model = "kokoro"` and `voices = ["af_heart", "am_liam"]`. `TTS_MODEL` still overrides the model, and `SPEECH_VOICE` still forces one of the listed voices. A new voice also needs a recorded `workers/audio/tts_down_<voice>.wav`, or the worker refuses to start. Restart the worker after a change.

## Budgets

Every model request emits one usage event. With `USAGE_DB` set to a SQLite file, events are kept for 180 days and the `[budgets.<name>]` tables cap spend. Each budget has `cap_usd`, a `period` (`lifetime` or a UTC `day`) and selectors: `mode` (`live` or `sandbox`), `roles` (a role or its parent; none means every role) and `cloud_only` (default true, so a local model is never capped).

- A sandbox request on a capped budget reserves its worst-case cost first. It is refused with `BudgetExceeded` when that would pass the cap, or when the ledger cannot be read. The caller never sends it.
- A request that times out counts at the estimate. A request that fails before it was sent releases its hold.
- A live request (the observers) never waits on the file. It reads a status refreshed every 10 seconds. A voice turn is not in any budget and is never refused for money.
- `SPEND_ENFORCE` is `on` (default: refuse, fail closed), `shadow` (log what would be refused, send) or `off` (no budget check, events still kept).
- Raising `cap_usd` in the file is the audited top-up: the next start writes a `budget_changes` row with the old and new cap.

## Data leaving the machine

`status` shows `data leaves machine: yes` for every entry whose host is not loopback or the host gateway. The worker logs one line per role at start, with entry, kind and model. It never logs a URL, path or key.

Set `remote_for_caller_content = "forbid"` under `[policy]` to refuse every role that sees caller speech on such an entry. The default is `"allow"`.

## Error bodies

A provider's error body can quote caller speech. Synapse blanks it where it arrives, for every provider kind. Logs, traces and error messages keep the status code and error type only.
