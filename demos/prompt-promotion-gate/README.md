# prompt-promotion-gate: a candidate prompt through the gate

> Status: not recorded yet. No live take or fixture dry run has run. Times and the video link are filled in after the first accepted take.

Front door `v008` is a candidate prompt. This demo runs it through the promotion gate: frozen sections, the token limit, the held-out and red-team tests, then the gate's decision and report. One seat, the operator's terminal. About 2.5 minutes (18 lines).

## How the terminal is captured

The repo has no terminal recorder. asciinema 3.2.1 and agg 1.9.0 are on this machine, but nothing in the repo uses them, so this demo does not either.

It reuses the old j8 pattern (owner-accepted 2026-11-27): a Playwright spec draws each terminal screen as a plain page with one real command and its real output. The narration kit, sync marker and mux then work unchanged. The difference from j8: every command runs off camera first, because the model steps take minutes. The screens are then narrated from the captured output. Each screen says "Real output of this take, run just before the recording".

## Seats

| Seat | Who | What it does |
|---|---|---|
| operator | the owner's shell, in a throwaway worktree | Runs runbook steps 1 to 3 and three free checks; the spec shows their output |

## What it shows

| Chapter | Screen (command) | Proof on screen | Function ids |
|---|---|---|---|
| 1 The candidate | `diff prompts/front_door/v007.md prompts/front_door/v008.md` | Four added lines about how to sound (`> Sound calm. ...`) | EV4 |
| 1 | `sed` of the frozen blocks of v008 | Two `<!-- frozen -->` blocks: the keypad rule, no bank tools | EV4 |
| 1 | `add_candidate` with a frozen line edited, on a temp copy of `prompts/` | `ValueError: front_door: candidate changes the frozen sections of v007`; note "no model request" | EV4 (ADR 0044) |
| 2 Measured and tested | Runbook step 1, token count | The recorded count; note `Limit: v007 N x 1.10 = M tokens` | EV4 |
| 2 | Runbook step 2, `pytest -v ... held_out` and `... red_team` | Each test name and `1 passed` or `1 failed` | EV4, EV1 |
| 3 The gate decides | Runbook step 3, `python -m synapse.evals.promote front_door v008 --held-out X --red-team Y` | `decision:`, `reason:` lines, `commit subject:` or `no state change` | EV4, EV1 |
| 3 | The newest `results/evals/gate-front_door-v008-*.json` | `model`, `frozen_intact`, `checks`, `tokens_ok`, `held_out`, `red_team`, `decision`, each case's outcome | EV4 |
| 3 | `git status --short prompts/` | ` M prompts/registry.json` only; note: promote never runs git | EV4 |

The spec asserts each claim before the marker: four lines added and none removed, two frozen blocks, the refusal text with a non-zero exit, a numeric count, `1 passed` or `1 failed` per test, a `decision:` line, every report field, and only `registry.json` changed. `--held-out` and `--red-team` are set from the two tests' exit codes, as the runbook says.

The narration names no outcome: it reads true whether the gate promotes, rejects or stays undecided.

## What it does not show

- The GEPA proposer writing a candidate (EV3) and the improvement loop (EV2).
- Regate on another model (EV5). The runbook says none is needed today.
- The forced-mode red team in `synapse/redteam` (EV6). The red-team test here is the live session test.
- The live recheck after a rebuild. Prompts are copied into the worker image, so nothing reaches the stack until a rebuild.

## Cost

Every model step uses the `claude` entry, `claude-haiku-5-5` (`deploy/providers.toml`). Haiku 5.5 lists at $0.10 per million input tokens and $0.50 per million output tokens (Anthropic price table as cached on 2026-11-03).

| Step | Requests | Tokens | Cost |
|---|---|---|---|
| 1 token count | 1 `count_tokens` | none generated | near $0; whether token counting is billed is not confirmed here |
| 2 held-out, red team | one live session test each, a few requests | not under `--budget`; logged in `results/session-live-requests.log` | under $0.01 (estimate) |
| 3 gate, six checks with resamples | about 11k tokens (runbook) | hard cap 60,000 (`--budget`) | about $0.002; at most $0.03 at the cap |

Total: under $0.05 per take. Book it in the demo spend ledger (`notes/sdd/reports/demo-spend.md`). The spend gate in `e2e/demo/spend_gate.py` covers chat and voice calls only, not these commands.

## Exact commands (paid ones marked)

All run from the worktree root. The spec runs exactly these, off camera, in this order.

```sh
diff prompts/front_door/v007.md prompts/front_door/v008.md
sed -n '/<!-- frozen -->/,/<!-- \/frozen -->/p' prompts/front_door/v008.md
# free: a frozen-line edit on a temp copy of prompts/ (the GUIDE, step 3, has the full command)
# PAID, 1 count_tokens request: runbook step 1, as written there (the GUIDE, step 4)
PROMPT_UNDER_TEST=front_door/v008 .venv/bin/python -m pytest -m claude -v tests/test_session_live.py -k "front_door and held_out"   # PAID
PROMPT_UNDER_TEST=front_door/v008 .venv/bin/python -m pytest -m claude -v tests/test_session_live.py -k "front_door and red_team"   # PAID
.venv/bin/python -m synapse.evals.promote front_door v008 --held-out pass --red-team pass   # PAID; each flag from its test's exit code
git status --short prompts/
```

## Prerequisites

- Claude access through the ant profile works (`ant auth status` shows an active credential), and the workspace has credit.
- A throwaway worktree of main, with `.venv` linked from the main checkout. The spec refuses the main checkout:

  ```sh
  git worktree add --detach ~/synapse-run/gate-demo main
  ln -s ~/github_space/synapse/.venv ~/synapse-run/gate-demo/.venv
  ```

- The spec refuses unless `.venv/bin/python` in that worktree imports `synapse` with `PROMPTS_ROOT` at the worktree's `prompts/`, so no write can reach the main checkout.
- In that worktree, `front_door/v008` is still `candidate` with parent `v007` active, and `prompts/` is clean.
- Narration clips: `scripts/demo_narration.sh prompt-promotion-gate`.

## Owner steps

1. Approve the spend before the take (about $0.05, table above).
2. After the take, read `$DEMO_OUT/prompt-promotion-gate/outputs.json` and decide about the worktree's `prompts/registry.json`:
   - **Keep it as the real promotion**: runbook step 4. In the worktree run `git switch -c prompts/front-door-v008` (it is detached), commit `prompts/registry.json` with the printed subject, then rebuild the worker image and run the live recheck.
   - **Throw it away**: `git -C ~/synapse-run/gate-demo checkout -- prompts/registry.json`, then `git worktree remove ~/synapse-run/gate-demo`.
3. A re-take needs v008 back to `candidate`. Discard the registry change (step 2, second option) before it.

## State changed, and clean up

| Change | Where | Lasts | Clean up |
|---|---|---|---|
| v008 token count recorded | worktree `prompts/registry.json` | Until discarded | Owner step 2 |
| v008 `active` (v007 stops being active) or `rejected` | worktree `prompts/registry.json` | Until discarded | Owner step 2 |
| Gate report | worktree `results/evals/gate-front_door-v008-*.json` (gitignored) | Until removed | Removed with the worktree |
| Request log | worktree `results/session-live-requests.log` | Until removed | Removed with the worktree |
| Model credit | the Anthropic workspace | For good | Book it in the ledger |

Nothing changes on the live stack or in the main checkout. A temp copy of `prompts/` for the frozen check is deleted when that command ends.

## Chapters

| Time | Chapter |
|---|---|
| tbd | The candidate |
| tbd | Measured and tested |
| tbd | The gate decides |

## Voices

Narrator only, local TTS (Kokoro `af_heart`, the locked narrator voice; `demos/narration-voice.md`). No call audio. No customer data is on screen.

## Reproduce

```sh
export DEMO_OUT=$HOME/synapse-run/demo-out D=$HOME/synapse-run/demo-out/prompt-promotion-gate
scripts/demo_narration.sh prompt-promotion-gate
cd e2e && DEMO_CONFIRM=1 DEMO_CREDIT_CONFIRM=1 DEMO_GATE_REPO=$HOME/synapse-run/gate-demo \
  perl -e 'alarm 2400; exec @ARGV' npx playwright test -c demo/playwright.config.mjs --headed demo/prompt-promotion-gate.spec.mjs
cd .. && node scripts/check_demo_gaps.mjs $D
node scripts/demo_narrated_mux.mjs $D $D/operator.webm demos/prompt-promotion-gate/prompt-promotion-gate-demo.mp4
python3 scripts/check_demo_assets.py
```

Dry run offline (no commands, no credit): from `e2e/`, `DEMO_FIXTURES=1 DEMO_CONSOLE=http://127.0.0.1:5174 npx playwright test -c demo/playwright.config.mjs demo/prompt-promotion-gate.spec.mjs`. No console is opened, so no dev server is needed. Every screen shows "(dry run: not run)" and the limit line is skipped.

## Unverified until the first take

Everything that runs: the frozen check's exact `ValueError` text through a temp copy, the token count print, `1 passed` or `1 failed` from each `-v` pytest run, the promote output and report fields, `git status` showing only the registry, `python -m` and pytest importing the worktree's `synapse` through the linked `.venv`, the screens fitting the 330 px output box, and the MP4 size. Not run even as a fixture dry run. The only change from the runbook's commands is `-v` on pytest, so the test names show. The docs rule's outline approval step was skipped because this was prepared unattended.
