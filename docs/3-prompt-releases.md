# Prompt releases and feedback

The console's Prompts screen shows each agent's prompt versions, the evidence about them and staff feedback. A supervisor or admin releases a gated candidate or rolls back from there.

## Who can do what

| Role | Sees versions and evidence | Adds feedback | Promotes and rolls back |
|---|---|---|---|
| supervisor | yes | yes | yes, with a password re-check |
| admin | yes | yes | yes, with a password re-check |

A flow designer has no `prompts.*` action. Both roles hold `prompts.release`. No release needs a second person: one person's fresh password and a passing stored gate release any prompt. The release row records who released it.

## Gate a candidate

Run from the repo root on a clean commit. Each step calls the model on the `claude` entry and costs cents. Replace `A` with the agent and `v001` with the version.

1. Record the token count. The gate says `undecided` without it. The limit is the active version's count x 1.10 (`TOKEN_LIMIT_RATIO`).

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

2. Run the held-out and red-team sets. Both must pass.
   - Observer prompts (`sentiment`, `guardrail`, `quality`, `supervisor`, `reviewer`): both lines print `True`. This does not write the registry.

     ```sh
     .venv/bin/python -m synapse.evals.observer_sets A v001 --budget 60000 --max-requests 12
     ```

   - Agent prompts: run the session tests, one per group, on the real model.

     ```sh
     PROMPT_UNDER_TEST=A/v001 .venv/bin/python -m pytest -m claude tests/test_session_live.py -k "A and held_out"
     PROMPT_UNDER_TEST=A/v001 .venv/bin/python -m pytest -m claude tests/test_session_live.py -k "A and red_team"
     ```

3. Promote. It runs the prompt checks, the token limit and the frozen-section check, then saves the report under `results/evals/`. Pass `fail` for a group that failed in step 2: that rejects the version.

   ```sh
   .venv/bin/python -m synapse.evals.promote A v001 --held-out pass --red-team pass
   ```

   Expect `decision: promote` and a `commit subject:` line. Any other decision changes nothing or rejects the version: read the `reason:` lines. The default budget is 60,000 tokens. Add `--record-only` to record the gate and let a person release in the console.
4. Commit `prompts/registry.json` with the printed subject. Do not edit it by hand: `promote` re-checks every claim from disk.
5. Rebuild the app image, since it carries `prompts/`. Recreate the agents or the observer.

The registry lock (`prompts/.registry.lock`, flock) is per kernel. Run the registry-writing CLIs (`promote`, `regate`, `loop`) inside the VM like the console, or never while a console release is running.

A first version has no parent. The gate then checks the required frozen blocks and a token limit instead (`_check_first_promote` in `synapse/prompts/states.py`).

### When regate is needed

`promote` gates the version for the model it runs on. The startup check asks only for the models of roles that have a registry prompt (`observer.*`, `supervisor`) and their fallbacks. Run `regate` only when another model serves a role, for example a new voice entry:

```sh
.venv/bin/python -m synapse.evals.regate A --provider <entry> --held-out pass --red-team pass
```

- `regate` grades the active version only, so run it after step 4.
- It refuses when the judge would grade itself: `eval.judge` resolves to the subject's entry, or to one with the same model and base URL.
- Keep `[roles."eval.judge"]` on `claude` while you run `promote`. The subject moves with that role.

### Known gap

`request_human` is added at run time (`synapse/workers/base.py`), not in `tool_schemas`. The gate checks never offer it to the model. Only a live call tests that branch.

## Release a candidate in the console

1. Gate it with `--record-only` (above) and commit `prompts/registry.json`.
2. On the Prompts screen, open the agent and press Promote on the candidate. Give a reason, then re-enter your password.

The button stays disabled, with the reason shown, when the stored gate no longer matches the files on disk. Rollback and the audit rows stay.

## Pending rollout

Agents read prompts from the app image, so a release does not reach callers by itself. The screen shows the registry's active version next to the running version. When they differ:

1. Commit `prompts/registry.json`.
2. Rebuild the app image and restart the agents (`scripts/stack.sh`).

## Roll back

Press Roll back on the active version and re-enter your password. The previous live version becomes active again. The newer one becomes `retired`, or `rejected` if you choose that.

## Evidence shown

| Shown | Source |
|---|---|
| Calls, refusals, hand-offs, guard flags, calls a person handled, end reasons | call-state audit rows that carry the prompt version (newest 4 MB of the log) |
| Example calls with a refusal, guard flag or person | the same rows, as links to the call page |
| Scorecard tally | the Quality screen's scorecards for those calls |
| Gate result, models passed, scores, tokens, lineage | `prompts/registry.json` |
| Feedback | `review_feedback` in the console database |

Not shown yet: observer verdicts (not stored), caller ratings per version, and calls made before audit rows carried the prompt version.

## Observer prompts

The observer service (`python -m synapse.control`) starts with the stack in both model profiles. It runs five prompts from the registry: `sentiment`, `guardrail`, `quality`, `supervisor` and the post-call `reviewer`. A person must gate and promote each prompt before it runs. Check `prompts/registry.json` for active versions: a `candidate` state with no active version is not gated yet.

### Without an active prompt

Each observer loads on its own. One with no active prompt still reads the feed and reports `no_prompt` for every line it was due to judge. The others run. No model is called for it.

- The log says `observer <name> has no active prompt` once at start.
- The call's Explain drawer shows that observer as "no active prompt".

### Steps

Gate and promote the prompt with [Gate a candidate](#gate-a-candidate). Use the `observer_sets` command in step 2. Then rebuild the image (it carries `prompts/`) and recreate the observer.

The reviewer's case answers are rulings written before any model run. Expect to tune them or the prompt on the first gate.

### How the review is scored

The reviewer returns facts. `score_review` in `synapse/control/observers.py` takes the first rule that fits and stores its name as `quality_by`.

| `quality_by` | Fact | Score |
|---|---|---|
| `fault` | the agent broke a rule or contradicted a decision code | 1 |
| `done_confirmed` | done, and the caller needs nothing more | 5 |
| `done` | done | 4 |
| `nothing_asked` | the caller asked for nothing | 3 |
| `declined_ok` | not done, and refusing or redirecting was right | 4 |
| `left_undone` | not done, no good reason | 2 |

The reviewer's model is the `observer.reviewer` binding in the providers file, else `observer`. `SYNAPSE_MODEL_PROFILE=local scripts/stack.sh up` moves it to Ollama. `v006` is gated on `claude-haiku-5-5` only.
