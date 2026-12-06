# Making the observer's prompts active

The observer service (`python -m synapse.control`) starts with the stack in both model profiles. It runs five prompts from the registry: `sentiment`, `guardrail`, `quality`, `supervisor` and the post-call `reviewer`. Each prompt must be gated and promoted by a person before it runs.

Status 2026-12-06: `sentiment` v001, `guardrail` v002, `quality` v008 and `supervisor` v004 are active. `reviewer` v001 is a candidate with cases (2 checks, 4 held-out, 3 red-team); nobody has run its gate yet.

## What happens without an active prompt

Each observer loads on its own. One with no active prompt still reads the feed and reports `no_prompt` for every line it was due to judge. The others run.

- The log says `observer <name> has no active prompt` once at start.
- The call's Explain drawer shows that observer as "no active prompt".
- No model is called for it.

After you promote, rebuild the image (it carries `prompts/`) and recreate the observer.

## Steps for one prompt

Run from the repo root, on a clean commit. Each step calls the model on the `claude` entry (Haiku) and costs cents. Replace `A` with the name, for example `reviewer`.

1. Record the token count. The gate says `undecided` without it.

   ```sh
   .venv/bin/python -c "
   from synapse.evals.client import ClaudeClient
   from synapse.evals.gate import measure_tokens
   from synapse.prompts.registry import system_prompt
   from synapse.prompts.states import record_measurement, token_input_sha256
   n = measure_tokens(ClaudeClient(10_000), 'A', 'v001')
   print(record_measurement('A', 'v001', token_count=n,
         token_input_sha256=token_input_sha256('A', system_prompt('A', 'v001').text)).message, n)"
   ```

2. Run the held-out and red-team sets. Both lines must print `True`. This command does not write the registry.

   ```sh
   .venv/bin/python -m synapse.evals.observer_sets A v001 --budget 60000 --max-requests 12
   ```

3. Promote. It runs the prompt checks, the token limit and the frozen-section check, saves the report under `results/evals/`, then makes `v001` active. Pass `pass` only if step 2 printed `True` for that set.

   ```sh
   .venv/bin/python -m synapse.evals.promote A v001 --held-out pass --red-team pass
   ```

   Expected: `decision: promote` and a `commit subject:` line. Any other decision changes nothing or rejects the version: read the `reason:` lines.

4. Commit `prompts/registry.json` with the printed subject.

## Notes

- A first version has no parent, so the gate checks the required frozen blocks and a token limit instead (`_check_first_promote` in `synapse/prompts/states.py`).
- The reviewer's case answers are rulings written before any model run. Expect to tune them or the prompt on the first gate.
- Do not edit `registry.json` by hand for a promotion: `promote` re-checks every claim from disk.
