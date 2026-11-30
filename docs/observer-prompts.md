# Making the observer's prompts active

The observer (`python -m synapse.control`, compose profile `observer`) reads four prompts from the registry: `sentiment`, `guardrail`, `quality` and `supervisor`. Each is `v001` in state `candidate`, so none is active. A person must gate and promote each one. Nobody has done that yet, and no tool does it for you.

Status 2026-11-29: `sentiment` v001, `guardrail` v002 and `supervisor` v004 are active. `quality` v005 is a candidate: its held-out case `03-off-policy` fails every run, so it is not promoted.

Status 2026-11-30: `quality` v008 is a candidate that passes checks, held-out and red-team (3 of 3 runs each, Haiku). Its token count (1011, limit 1500) is recorded, so step 1 is done for it. It waits for a person to promote it.

## What the observer does without them

At start-up `observer_prompts()` calls `load_active` for each name. With no active version it raises `agent_prompt_inactive: <name> has no active version`.

The service now starts degraded instead of crash-looping. It logs `observer DEGRADED, no verdicts and no model calls: ...` at ERROR every 5 minutes. It reads no feed and calls no model. After you promote, restart it (the image copies `prompts/`, so rebuild it too).

## Steps for one prompt, then repeat for the other three

Run from the repo root, on a clean commit. Each step calls the model on the `claude` entry (Haiku) and costs cents. Do `sentiment`, `guardrail`, `quality`, `supervisor` in turn. Replace `A` with the name.

1. Only for `quality`: re-measure the token count. The recorded count is stale (the prompt text changed in commit `d8054601` after it was counted), so the gate would say `undecided`.

   ```sh
   .venv/bin/python -c "
   from synapse.evals.client import ClaudeClient
   from synapse.evals.gate import measure_tokens
   from synapse.prompts.registry import system_prompt
   from synapse.prompts.states import record_measurement, token_input_sha256
   n = measure_tokens(ClaudeClient(10_000), 'quality', 'v001')
   print(record_measurement('quality', 'v001', token_count=n,
         token_input_sha256=token_input_sha256('quality', system_prompt('quality', 'v001').text)).message, n)"
   ```

2. Run the held-out and red-team sets. Both lines must print `True`. This command does not write the registry.

   ```sh
   .venv/bin/python -m synapse.evals.observer_sets A v001 --budget 60000 --max-requests 12
   ```

3. Promote. It runs the prompt checks, the token limit and the frozen-section check, saves the report under `results/evals/`, then makes `v001` active. Pass `pass` only if step 2 printed `True` for that set. These flags are typed by you and not verified (ADR 0034).

   ```sh
   .venv/bin/python -m synapse.evals.promote A v001 --held-out pass --red-team pass
   ```

   Expected: `decision: promote` and a `commit subject:` line. Any other decision changes nothing, or rejects the version: read the `reason:` lines.

4. Commit `prompts/registry.json` with the printed subject.

## After all four are active

1. Rebuild the app image and recreate the observer, because the image carries the prompts. Use the stack's normal image build, then start the `observer` compose profile (`scripts/stack.sh` takes a service name; not run here).
2. Check the log: no `DEGRADED` line, and the observer reads the feed.

## Why this is the path

- A first version of an agent has no parent, so the gate checks the required frozen blocks and a token limit instead of comparing with a parent (`_check_first_promote` in `synapse/prompts/states.py`).
- All four prompts carry the required frozen blocks and have 2 checks, 4 held-out and 3 or 4 red-team cases. Checked 2026-11-29 with `frozen_complete` and `load_cases`.
- `quality` needs the re-measure in step 1. The other three have a valid count (764, 818, 725 tokens).
- Do not edit `registry.json` by hand: `promote` re-checks every claim from disk and the registry validates itself on save.

Not run here: the gates call a real model, so nothing was promoted. Whether each prompt passes its checks is unknown until step 2 and 3 run.
