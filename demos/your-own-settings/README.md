# Your own settings

> Status: not recorded (PL03). The spec and `narration.json` are authored against the current product (2026-11-30); nothing has run against the live stack.

Settings holds a person's own password and how the console looks. The video switches the theme and the density, shows the password rules, and then repeats a wrong current password until the console says "Too many attempts." About 1:00, 10 lines (121 words), one seat.

## Seats

| Seat | Login | On camera |
|---|---|---|
| supervisor | a fresh made-up supervisor | Settings: Theme, Density, Password form |

## Chapters

| Time | Chapter | Proof on screen | Function ids |
|---|---|---|---|
| tbd | Open | Title card |  |
| tbd | 1 Theme and density | Theme group Dark/Light, Density group Compact/Comfortable | F11 |
| tbd | 2 Password rules and lock | "12 to 256 characters", "The current password is not correct.", six tries, "Too many attempts." | F11 |

The spec asserts every narrated claim: `data-theme` and `data-density` on the page, the rules text, the wrong-password message, and the "Too many attempts." message after the sixth try.

## What it does not show

- A successful password change (it ends every session of the user).
- Another person's password: nobody can reset it from the console.
- The routing-mode panel a supervisor also sees.

## Owner steps before each take

1. Stack up with the demo roster; `demo-admin-1` exists.
2. Clips made (see Reproduce).

## What a take changes

One made-up user (`your-own-xxxxxx`) created by `demo-admin-1` through the API, activated off camera, and disabled by the spec at the end. Five wrong tries lock only that user's bucket for 15 minutes (`synapse/console/throttle.py`). A roster login must never be used here: it would lock for 15 minutes.

## Takes

| Run | Result |
|---|---|
| not recorded yet | |

## Reproduce

```sh
export DEMO_OUT=$HOME/synapse-run/demo-out D=$HOME/synapse-run/demo-out/your-own-settings
scripts/demo_narration.sh your-own-settings
cd e2e && DEMO_CONFIRM=1 DEMO_ROSTER=$PWD/../secrets/demo-roster.md perl -e 'alarm 480; exec @ARGV' npx playwright test -c demo/playwright.config.mjs --headed demo/your-own-settings.spec.mjs
cd .. && node scripts/check_demo_gaps.mjs $D
node scripts/demo_narrated_mux.mjs $D $D/supervisor.webm $D/your-own-settings-demo.mp4
python3 scripts/check_demo_assets.py
```

From a worktree, set `DEMO_ROSTER` to the main checkout's roster. Narration clips need the live tts service, so `scripts/demo_narration.sh` runs only with the stack up.

No fixture dry run: this take needs real sign-ins and activation.

## Before recording: UNVERIFIED

- Checked: `node --check` and eslint (recommended rules) on the spec, the narration ids against the spec, `check_demo_assets.py`.
- Not generated: the narration clips (`scripts/demo_narration.sh` needs the live tts service). The first take also checks the line lengths against the real clips.
- Never run live: the spec itself. Selectors and texts come from the console source, not from a run. The lock is read from `throttle.py` (5 failures, then a locked sixth try) and `PasswordForm.tsx` (fields stay after a wrong current password).
