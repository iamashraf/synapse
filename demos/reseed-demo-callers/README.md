# Reseed the demo callers

> Status: not recorded. The spec and narration are written; no live take or dry run has run. Times are filled in after the first accepted take.

The demo callers C2001 to C2003 are used up by calls: a frozen card stays frozen. One script resets them, writes new credentials to a private file, and prints counts only. One seat (operator), about 45 seconds, 10 narrated lines.

## What it shows

| Screen | Command | What the screen proves |
|---|---|---|
| 1 | `DEMO_RESEED_CONFIRM=1 scripts/demo_reseed.sh` | Steps 1/6 to 6/6, then the verify counts (cards by status, card orders) and the done line |
| 2 | `awk ... seed-callers.env \| sort \| uniq -c` | The seed file counted by kind (customer-id, pin, dob, ...), never a value |
| 3 | `stat -f ... seed-callers.env` | Mode 600 and a modified time from this take |

The spec asserts all six step lines, the `cards [` and `card_orders [` lines and the done line. It refuses to record if any pin, card ending or date of birth from the seed file appears on any screen.

## What it does not show

- The erase of C2001 to C2003 on `/admin/privacy`. It needs a superuser and comes first ([runbook](../reseed-demo-callers.md)).
- The fresh callers C2004 to C2006. A reset leaves them alone.
- The voice enrolment inside step 4, beyond the one line it prints.

## Seats and logins

One seat, the operator, in a terminal drawn as a plain page. No console login. The spec reads `.secrets/demo/seed-callers.env` on the host to check the screens, and never prints it.

## Prerequisites

- The live stack is up with `STACK_DEMO=1`, and `localhost/synapse-app:latest` holds the card_orders fix (`STACK_DEMO=1 scripts/build_images.sh app`).
- C2001 to C2003 are erased first (owner step 1). This is the state PL06 prove-the-record leaves, or the owner's own erase.
- `DEMO_REPO` names the main checkout (it holds `.secrets` and the voice WAVs). With a voiceprint store, `$VOICE_WAV_DIR` holds `enrol-1.wav` to `enrol-3.wav` (see the runbook).
- Clips made: `scripts/demo_narration.sh reseed-demo-callers`.

## State it changes, and clean up

| Change | Lasts | Clean up |
|---|---|---|
| C2001 to C2003: cards, card orders, new credentials, voice re-enrolled | Until the next demo call uses them | None. This is the reset |
| Call-state recreated when C2001 is re-enrolled | A few seconds of restart | None. The stack's own overlays are kept (the script checks them) |
| Backup of the old state and seed file | Until the spec ends | The spec deletes `$DEMO_OUT/reseed-demo-callers/backup` (it holds the old seed file in clear) |

C2004 to C2006 and every other customer, call and audit row stay as they are.

## Owner steps

1. Before the take: erase C2001 to C2003 on `/admin/privacy` as the superuser. Each erasure must end `done`.
2. After the take: nothing. The new credentials are in `.secrets/demo/seed-callers.env`.

Run it after any take that used C2001 to C2003 (the voice demos, `failed-check-and-unlock`), never in the middle of a series that still needs the old values.

## Reproduce

```sh
export DEMO_OUT=$HOME/synapse-run/demo-out DEMO_REPO=$HOME/github_space/synapse
scripts/demo_narration.sh reseed-demo-callers
cd e2e && DEMO_CONFIRM=1 DEMO_RESEED_CONFIRM=1 npx playwright test -c demo/playwright.config.mjs --headed demo/reseed-demo-callers.spec.mjs
cd .. && node scripts/demo_narrated_mux.mjs $DEMO_OUT/reseed-demo-callers $DEMO_OUT/reseed-demo-callers/operator.webm demos/reseed-demo-callers/reseed-demo-callers-demo.mp4
python3 scripts/check_demo_assets.py
```

Dry run: `DEMO_FIXTURES=1` (no command runs, nothing is read).

## Demo data

Synapse Bank and its customers are fictional. The screens show step names, counts and file modes. No customer ID, date of birth, PIN or card ending is shown.

## Chapters

| Time | Chapter |
|---|---|
| tbd | The reseed runs |
| tbd | The file, counted |
| tbd | Private and fresh |

## Takes

| Run | Result |
|---|---|
| - | Not recorded yet |

## Before recording

- UNVERIFIED: the verify lines print as `cards [...]` and `card_orders [...]` (read from `scripts/demo_reseed.sh`, not run).
- UNVERIFIED: the whole output fits the 440 px screen. If it does not, the spec needs a smaller font or two screens.
- UNVERIFIED: a recreate of call-state inside the take finishes inside the 25 minute limit and leaves the stack healthy.
