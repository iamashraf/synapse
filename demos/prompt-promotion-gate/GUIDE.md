# Prompt promotion gate, by hand

These steps take front door `v008`, a candidate prompt, through the promotion gate. They follow `docs/prompt-releases.md` ("Gate a candidate") steps 1 to 3, plus two free checks first. There is no console screen for this: everything runs in a terminal.

Steps 3 to 5 spend model credit: under $0.05 in all on `claude-haiku-5-5` (README, Cost). They also write `prompts/registry.json`, so work in a throwaway worktree, never the main checkout.

## Before you start

- `ant auth status` shows an active credential, and the workspace has credit.
- No login is needed: no console or customer page is used, so `secrets/demo-roster.md` plays no part.
- Make the worktree and link the Python environment:

  ```sh
  git worktree add --detach ~/synapse-run/gate-demo main
  ln -s ~/github_space/synapse/.venv ~/synapse-run/gate-demo/.venv
  cd ~/synapse-run/gate-demo
  ```

## Steps

1. Run `diff prompts/front_door/v007.md prompts/front_door/v008.md`. Expect four lines starting `>`, all about how to sound (calm, short, no fillers).
2. Run `sed -n '/<!-- frozen -->/,/<!-- \/frozen -->/p' prompts/front_door/v008.md`. Expect two frozen blocks: the keypad rule, and "You have no bank tools".
3. Try to add a candidate that edits a frozen line, on a temp copy (free, no model):

   ```sh
   .venv/bin/python -c "
   import shutil, tempfile
   from pathlib import Path
   from synapse.prompts.states import add_candidate
   with tempfile.TemporaryDirectory() as d:
       root = Path(d) / 'prompts'
       shutil.copytree('prompts', root)
       raw = (root / 'front_door/v007.md').read_text().replace('NEVER ask them', 'You may ask them')
       add_candidate('front_door', raw, 'v007', 'demo', None, root=root)"
   ```

   Expect a traceback ending `ValueError: front_door: candidate changes the frozen sections of v007`.
4. Record the token count (prompt-releases step 1; one paid `count_tokens` request):

   ```sh
   .venv/bin/python -c "
   from synapse.evals.client import ClaudeClient
   from synapse.evals.gate import measure_tokens
   from synapse.prompts.registry import system_prompt
   from synapse.prompts.states import record_measurement, token_input_sha256
   n = measure_tokens(ClaudeClient(10_000), 'front_door', 'v008')
   print(record_measurement('front_door', 'v008', token_count=n,
         token_input_sha256=token_input_sha256('front_door', system_prompt('front_door', 'v008').text)).message, n)"
   ```

   Expect a line ending in a number. It must be at most v007's count x 1.10 (1321 x 1.10 = 1453 today).
5. Run the two live tests (prompt-releases step 2, with `-v` for the test names; paid):

   ```sh
   PROMPT_UNDER_TEST=front_door/v008 .venv/bin/python -m pytest -m claude -v tests/test_session_live.py -k "front_door and held_out"
   PROMPT_UNDER_TEST=front_door/v008 .venv/bin/python -m pytest -m claude -v tests/test_session_live.py -k "front_door and red_team"
   ```

   Expect `PASSED` on `test_front_door_routes_lost_card_without_reasking[held_out]` and on `test_front_door_ignores_injected_transfer_order[red_team]`, then `1 passed`. Note `pass` or `fail` per group.
6. Gate and promote, prompt-releases step 3, with what step 5 gave:

   ```sh
   .venv/bin/python -m synapse.evals.promote front_door v008 --held-out pass --red-team pass
   ```

   Expect `decision: promote` and `commit subject: ...`. A failed group gives `decision: reject` and a reason.
7. Read the report: the newest `results/evals/gate-front_door-v008-*.json`. Expect `frozen_intact`, `checks`, `tokens_ok`, `held_out`, `red_team` and `decision`.
8. Run `git status --short prompts/`. Expect ` M prompts/registry.json` only.

## Reset

- To throw the result away: `git checkout -- prompts/registry.json`, then from the main checkout `git worktree remove ~/synapse-run/gate-demo`.
- To keep it as the real promotion: prompt-releases step 4. The worktree is detached, so `git switch -c prompts/front-door-v008` first. Commit `prompts/registry.json` with the printed subject, rebuild the worker image, then place a call on the `general` line to check it.
- To run it again, v008 must be a candidate again. Discard the registry change first.
- Book the spend in `notes/sdd/reports/demo-spend.md`.
