# Setup with the local model profile

```sh
brew install python@3.14 podman node git gh ollama
```

```sh
curl -LsSf https://astral.sh/uv/0.13.5/install.sh | sh
```

```sh
gh auth login
```

```sh
git clone https://github.com/iamashraf/synapse.git && cd synapse
```

```sh
podman machine init --cpus 2 --memory 16384 --disk-size 60
```

```sh
podman machine start
```

```sh
OLLAMA_CONTEXT_LENGTH=16384 ollama serve
```

```sh
scripts/ollama_models.sh pull
```

```sh
STACK_DEMO=1 scripts/setup.sh
```

```sh
scripts/synapse init
```

```sh
scripts/synapse trust-ca --yes
```

```sh
scripts/synapse doctor --brief
```

```sh
for e in ollama-t2 ollama-t1 ollama-t3 ollama-t3-judge; do SYNAPSE_MODEL_PROFILE=local .venv/bin/python -m synapse.providers probe $e; done
```

```sh
scripts/seed knowledge
```

```sh
STACK_DEMO=1 STACK_MTLS=1 SYNAPSE_MODEL_PROFILE=local scripts/preflight
```

```sh
STACK_DEMO=1 STACK_MTLS=1 STACK_MCP=1 SYNAPSE_MODEL_PROFILE=local scripts/stack.sh up
```

The stack includes a Postgres container (`callstate-postgres`) for call-state, and runs flows on the graph engine. To use SQLite and the state machine instead, put `STORE_BACKEND=sqlite` in `.env` before the first `up`.

```sh
scripts/stack.sh status
```

With `STACK_TTS_MLX=1`, an exited `tts` container does not fail `status`, because the host `tts-mlx` service does the speech. `status` still prints the row, and still exits 1 if `tts-mlx` is not running healthy.

```sh
scripts/seed staff
```

```sh
scripts/seed connectors
```

```sh
scripts/seed console-tools
```

```sh
scripts/seed bank
```

```sh
scripts/seed callers
```

```sh
scripts/seed lines
```

```sh
scripts/seed escalation
```

```sh
scripts/seed observers
```

```sh
STACK_DEMO=1 STACK_MTLS=1 STACK_MCP=1 SYNAPSE_MODEL_PROFILE=local scripts/stack.sh studio
```

```sh
scripts/studio_reset.sh base --yes --seed-only
```

```sh
STACK_DEMO=1 STACK_MTLS=1 STACK_MCP=1 SYNAPSE_MODEL_PROFILE=local scripts/stack.sh up --test
```

```sh
scripts/smoke_call
```

```sh
STACK_DEMO=1 STACK_MTLS=1 STACK_MCP=1 SYNAPSE_MODEL_PROFILE=local scripts/stack.sh up
```
