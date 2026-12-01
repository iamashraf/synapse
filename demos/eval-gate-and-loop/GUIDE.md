# Eval gate and loop: do it by hand

These steps repeat the demo from a terminal in a throwaway worktree. Steps 3 and 6 spend model credit.

## Before you start

- `ant auth status` shows an active credential, with credit.
- A worktree of main with `.venv` and `models/` linked (README, Prerequisites). Work in it, never in the main checkout.

## Steps

1. Run `.venv/bin/python scripts/eval_gate.py --estimate`. Expect `answers and judge  about 1,180 requests ...`. Free.
2. Run `.venv/bin/python -m pytest -v tests/test_eval_gate.py tests/test_eval_answers.py tests/test_eval_harness.py -k "judge_down or judge_outage or total_outage or partial_judge_outage"`. Expect 6 passed. Free, fake judges.
3. Run `.venv/bin/python scripts/eval_gate.py --set tune --sample 8`. Paid. Expect a table of targets and an exit code of 0, 1 or 2 (`echo $?`). 2 means something stayed ungraded.
4. Run `.venv/bin/python -m pytest -v tests/test_gepa.py -k "never_activates or hard_cap or denylist or frozen_change"`. Expect 9 passed. Free.
5. Print the versions: `.venv/bin/python -c "import json; [print(k, v['state']) for k, v in json.load(open('prompts/registry.json'))['agents']['lost_card']['versions'].items()]"`. Expect one `active` and no `candidate`.
6. Run `.venv/bin/python -m synapse.evals.gepa lost_card --budget-usd 2 --rounds 2 --run-id by-hand --live`. Paid. Expect `proposed vNNN (candidate; gate and a person decide)`.
7. Print the versions again (step 5). Expect the same active version and one new `candidate`. `git status --short prompts/` shows only `prompts/` changed.

## Reset

In the worktree: `git checkout -- prompts && git clean -fd prompts`. Remove the worktree when done.
