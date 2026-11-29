# Local models

`deploy/local-models.toml` lists the Ollama models Synapse would use when every agent runs on this machine. `scripts/ollama_models.sh` reads it and pulls what is missing. It exists so any Mac with Ollama can get the same model set with one command.

## Manifest

One `[[model]]` block per role. Keys: `role`, `tag`, `tier`, `size_gb`, `needs_tools`, `needs_json`, `required`, `escalate` (the next tier up), `notes`.

| Role | Model | Tier | Size | Why |
|---|---|---|---|---|
| summariser | `qwen3:1.7b` | T1 | 1.4 GB | summaries, memory extract, sentiment |
| escalate-t1 | `qwen3:4b` | T1+ | 2.5 GB | next step if the 1.7b fails schema checks |
| voice | `llama3.1:8b` | T2 | 4.9 GB | voice, guardrail, quality; no thinking |
| builder | `gpt-oss:20b` | T3 | 13 GB | builder and judge, batch only |

Embeddings stay on the bge-small ONNX model. Ollama is not used for them.

## Commands

```sh
scripts/ollama_models.sh list              # manifest vs installed
scripts/ollama_models.sh check             # exit 1 if a required model is missing
scripts/ollama_models.sh pull              # pull only missing models
scripts/ollama_models.sh pull --dry-run --role voice
scripts/ollama_smoke.sh                    # chat, tool, schema, thinking-off, one model at a time
```

Options: `--role <name>`, `--dry-run`, `--host <host:port>` (sets `OLLAMA_HOST`), `--require` (fail instead of exit 0 when Ollama is absent). `OLLAMA_HEADROOM_GB` (default 20) is the free disk kept after each pull.

The scripts only add models. They never delete, stop or unload one that they did not test.

## Thinking off

Over `/v1`, send `reasoning_effort: "none"` for qwen3. A `/no_think` prefix in the prompt does not work. `gpt-oss` cannot turn thinking off; use `low`.

## MODEL_PROFILE

The planned `SYNAPSE_MODEL_PROFILE=local` switch (see the local models spec) will point providers at these tags. This manifest is the source of the tags and tiers. Nothing in the stack reads it yet.
