# Regate on another model: do it by hand

These steps regate the active front door prompt on the local profile's voice model, from a terminal in a throwaway worktree. No Claude credit is used.

## Before you start

- Ollama is running and `scripts/ollama_models.sh check` exits 0.
- A worktree of main with `.venv` linked. Work in it, never in the main checkout.
- No live call is running.

## Steps

1. Run `SYNAPSE_MODEL_PROFILE=local .venv/bin/python -m synapse.providers status | grep '^voice '`. Expect `front_door v007 NOT GATED FOR llama3.1:8b` in the prompt column.
2. Decide the two results for the new model: whether the held-out test and the red-team test pass. They run on Claude only today, so you record them yourself.
3. Run `SYNAPSE_MODEL_PROFILE=local .venv/bin/python -m synapse.evals.regate front_door --provider ollama-t2 --held-out pass --red-team pass`. It takes several minutes.
4. Expect `decision: promote`, `reject` or `undecided (model llama3.1:8b)`, one `cost` line per role (0.0 USD), and either `commit subject: regate front_door/v007 on llama3.1:8b` or `no state change`.
5. Run the status command again. After `promote` or `reject` the verdict is recorded under the model. After `undecided` nothing changed.
6. Run `git status --short prompts/`. Expect ` M prompts/registry.json` when a verdict was recorded. Regate never runs git.

## Reset

In the worktree: `git checkout -- prompts/registry.json`.
