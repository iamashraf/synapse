# Flow command line

> Status: authored, not recorded. The spec and narration are written against the current console. No live take and no fixture dry run has run. Times are filled in after the first accepted take.

The operator validates, publishes, binds and rolls back a flow from a terminal, with no console. A broken file is refused, a version needs a reason to go live, a roll back moves the line with it, and every step is a row in the audit record. One seat, about 2.5 minutes, 15 narrated lines. Free: no model call, no stack.

## What it shows

| Chapter | Seat | On screen | Function ids |
|---|---|---|---|
| 1 Validate | Operator | `validate` on a broken file: two issue lines, exit 1; the fixed file: no output, exit 0 | H5, FE13 |
| 2 Publish and bind | Operator | `add`, `publish --reason` for v001 and v002; `bind --test-only`; `status`: v002 active and the line on v002 | H5, FE13 |
| 3 Roll back and the record | Operator | `rollback --reason`: v001 active, the line moved; `unbind`; the last 9 `audit` rows with the reasons and the chain head | H5, FE13 |

The spec runs every command off camera first, in order, and asserts what each narration line says: the exit codes, the missing-step issue, the candidate and active messages with their reasons, the status lines, and the reasons in the audit rows. The screens then show that output.

## What it does not show

- The same actions in the console. See build-and-publish-a-flow, reject-a-draft and point-a-line-and-roll-back.
- `reject` on the command line. The console demo reject-a-draft covers rejecting.
- A public line. The line is test-only and has no phone number.

## Seats and logins

| Seat | Login | Window |
|---|---|---|
| Operator | The owner's shell, in a throwaway worktree. The commands run as the user `operator` (`LOGNAME` and `USER` are set), so no real user name reaches the video | Terminal drawn as a page |

## Prerequisites

- A linked worktree of main, fresh for each take, with `.venv` linked in: `git worktree add --detach <dir> main && ln -s <main>/.venv <dir>/.venv`. Set `DEMO_CLI_REPO=<dir>`.
- The spec refuses the main checkout, a worktree whose python imports another `synapse`, and a worktree that already holds `flows/bd06_cli`.
- Clips made: `scripts/demo_narration.sh flow-cli`.

## State it changes, and clean up

| Change | Lasts | Clean up |
|---|---|---|
| `flows/bd06_cli/`, registry and audit rows, and a bound then unbound line, in the throwaway worktree only | Until the worktree is removed | `git worktree remove --force <dir>`. The main checkout and the live stack are never touched |

## Reproduce

```sh
export DEMO_OUT=$HOME/synapse-run/demo-out D=$HOME/synapse-run/demo-out/flow-cli
scripts/demo_narration.sh flow-cli
cd e2e && DEMO_CONFIRM=1 DEMO_CLI_REPO=<dir> perl -e 'alarm 600; exec @ARGV' npx playwright test -c demo/playwright.config.mjs --headed demo/flow-cli.spec.mjs
cd .. && node scripts/check_demo_gaps.mjs $D
node scripts/demo_narrated_mux.mjs $D $D/admin.webm demos/flow-cli/flow-cli-demo.mp4
python3 scripts/check_demo_assets.py
```

From a worktree, set `DEMO_ROSTER` to the main checkout's roster file. Dry run offline: `DEMO_FIXTURES=1 DEMO_CONSOLE=http://127.0.0.1:5174` draws every screen with "(dry run: not run)" and runs nothing.

## Demo data

Synapse Bank is fictional. A "Demo data" tag stays on screen. Hash values are cut to dots plus their last 4 characters. The operator name on screen is `operator`.

## Chapters

| Time | Chapter |
|---|---|
| tbd | Validate |
| tbd | Publish and bind |
| tbd | Roll back and the record |

## Takes

| Run | Result |
|---|---|
| - | Not recorded yet |

## Before recording

- Verified by a run on 2026-12-01: every command, in order, in a scratch worktree, with the spec's own assertions (the real commands, no narration clips and no recording). The screens' text is real output.
- UNVERIFIED: pacing. The narration clips are not made (they need the stack's tts service), so line lengths are estimates.
- The audit tail shows 9 lines: the 8 rows of this take and the head. A worktree with other rows later in the chain would not change that, because the take's rows are the last.
