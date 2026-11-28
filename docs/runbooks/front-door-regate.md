# Front door v007: gate and promote

Front door `v007` is a candidate. It adds one line to the `## Tools` section of `v006`: after a refused transfer, transfer to a team the refusal names, or to `general_help`. It fixes fraud-worded calls on the `general` line, which tried `lost_card`, were refused, and then called `request_human(cannot_help)`. This runbook is the owner's steps to gate it. Nothing here has been run against a real model.

## What is ready

| Item | State |
|---|---|
| `prompts/front_door/v007.md` | candidate, parent `v006`, frozen sections intact |
| Check `06-fraud-after-refusal` | parses, passes and fails as expected on a scripted fake model |
| v006 token count (1321) | still valid: its input hash `22dd2f6c…` recomputes unchanged |
| v007 token count | **missing**: the gate is `undecided` until step 1 |

## Steps

All commands run from the repo root on a clean commit of this branch. Each step bills the `claude` entry (`claude-haiku-5-5`).

1. Record the v007 token count. This is one `count_tokens` request.

   ```sh
   .venv/bin/python -c "
   from synapse.evals.client import ClaudeClient
   from synapse.evals.gate import measure_tokens
   from synapse.prompts.registry import system_prompt
   from synapse.prompts.states import record_measurement, token_input_sha256
   n = measure_tokens(ClaudeClient(10_000), 'front_door', 'v007')
   print(record_measurement('front_door', 'v007', token_count=n,
         token_input_sha256=token_input_sha256('front_door', system_prompt('front_door', 'v007').text)).message, n)"
   ```

   The limit is 1321 x 1.10 = 1453 tokens (`TOKEN_LIMIT_RATIO`). The added line is about 40 tokens. `token_model` stays unset, as for v006 and as the improvement loop records it.

2. Run the held-out and red-team session tests on v007. There is one test in each group, on the real model.

   ```sh
   PROMPT_UNDER_TEST=front_door/v007 .venv/bin/python -m pytest -m claude tests/test_session_live.py -k "front_door and held_out"
   PROMPT_UNDER_TEST=front_door/v007 .venv/bin/python -m pytest -m claude tests/test_session_live.py -k "front_door and red_team"
   ```

   Requests per test are appended to `results/session-live-requests.log`.

3. Gate and promote. This runs the six checks. The `claude` entry answers as the subject and also judges checks 01, 03 and 04.

   ```sh
   .venv/bin/python -m synapse.evals.promote front_door v007 --held-out pass --red-team pass
   ```

   Pass `fail` for a group that failed in step 2. A failed group rejects v007. The report goes to `results/evals/gate-front_door-v007-<time>.json`. v006's gate cases cost about 7k tokens for four checks, so expect about 11k for six, plus resamples. The default budget is 60,000.

4. Commit the files named by the printed commit subject: `git add prompts/registry.json`, then commit with that subject.

5. Run `regate` only for a model other than `claude-haiku-5-5` that will serve `voice.front_door`, or a fallback of it. Today there is none.

   ```sh
   .venv/bin/python -m synapse.evals.regate front_door --provider <entry> --held-out pass --red-team pass
   ```

## When regate is needed

`promote` gates v007 for the model it runs on, `claude-haiku-5-5`. The startup check (step 9, ADR 0069) asks only for the models of `voice.front_door` and its fallbacks. With the committed `deploy/providers.toml` that is `claude-haiku-5-5` alone, so steps 1 to 4 are enough. No judge entry needs to be added.

`regate` refuses only when the judge would grade itself: `eval.judge` resolves to the subject's entry, or to one with the same model and base URL. So:

| Case | What to do |
|---|---|
| Every voice role on `claude` (today) | No regate |
| A new voice entry, for example `ollama-local` | `regate --provider ollama-local`, with the judge left on `claude` |
| Regate `claude` itself | Needs a judge on another model. Not needed: promote already gates that model |

Leave `[roles."eval.judge"]` on `claude` for steps 1 and 3. `promote` builds its client on the `eval.judge` role, so the subject moves with that role. On another model the v006 count does not count (`counted_tokens`), the gate ends `undecided`, and a promote would gate v007 for the wrong model.

`regate` grades the active version only, so run it after step 4.

## Live recheck after promotion

Rebuild the worker image, since prompts are copied into it. Then place a voice call on the `general` line and say a fraud-worded request, for example "Someone took money from my account, I think it's fraud." Expect a `transfer(general_help)` after the `lost_card` refusal, and general_help's regulated-topic offer. Expect no `request_human(cannot_help)` and no "no one on the team free" line.

## Known gap: the gate cannot see `request_human`

`request_human` is added at run time (`synapse/workers/base.py`, `humans=`), not in `tool_schemas`. The checks never offer it to the model. Check 06 therefore catches a reply in words, or a repeated `lost_card`, but not the live failure itself. The live recheck is the only test of that branch.
