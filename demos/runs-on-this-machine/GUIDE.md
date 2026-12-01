# Where each model runs: do it by hand

These steps repeat the demo without the spec. Everything runs in a terminal in the repo checkout (it needs `.venv`).

## Steps

1. `SYNAPSE_MODEL_PROFILE=cloud .venv/bin/python -m synapse.providers status | sed 's/ *probe:.*//'`. Expect every row `data leaves machine: yes`.
2. Same with `SYNAPSE_MODEL_PROFILE=local`. Expect every row `data leaves machine: no`.
3. `scripts/ollama_models.sh list`. Expect the manifest with each model `installed`.

## Reset

Nothing.
