# Users and invites

> Status: not recorded (PL02). The spec and `narration.json` are authored against the current product (2026-11-30); nothing has run against the live stack.

An admin adds a supervisor and assigns a team. The invite code, shown once, becomes a login on the activation page. The new supervisor adds an agent, then disables it: the row stays and the history stays. About 2:00, 17 lines (180 words), 2 seats.

## Seats

| Seat | Login | On camera |
|---|---|---|
| admin | `demo-admin-1` | Users: Add user (role Supervisor), invite code (blurred), team |
| supervisor | a fresh made-up user (no roster login) | Activate, sign in, Users, Add agent, Disable |

## Chapters

| Time | Chapter | Proof on screen | Function ids |
|---|---|---|---|
| tbd | Open | Title card |  |
| tbd | 1 Admin adds a supervisor | Add user (role Supervisor), one-time invite code blurred, row "Invited", Assign team | F7 |
| tbd | 2 Invite becomes a login | Activate your account, password rules, "Your account is ready", sign in | F7 |
| tbd | 3 Supervisor adds and disables an agent | "You see and manage the agents of your team.", Add agent, Disable dialog "Their history stays.", row "Disabled" | F7 |

The spec asserts every narrated claim: each dialog title and button, the invite code present but blurred, the "Invited" and "Disabled" statuses, the "Their history stays." text, and that the disabled row stays in the list.

## What it does not show

- Change roles and the Teams dialog.
- Flow designers: the Users page offers admin to supervisor only today. BLOCKED-PRODUCT for "admin adds a flow designer", smallest build: a role choice in the Add dialog (the API already allows it, `authz.CREATES`).
- A people-approval step: there is none in the current product.
- Enabling a disabled user.

## Owner steps before each take

1. Stack up with the demo roster.
2. `demo-admin-1` exists and `Team Alpha` exists (seeded).
3. Clips made (see Reproduce).

## What a take changes

Two users with made-up names `users-and-in-xxxxxx` and `users-agent-xxxxxx`: the supervisor is disabled by the spec at the end (off camera), the agent ends Disabled. Users are never deleted, so both rows stay for good. A team assignment. Each fresh run uses new names, so a retake needs no cleanup.

## Takes

| Run | Result |
|---|---|
| not recorded yet | |

## Reproduce

```sh
export DEMO_OUT=$HOME/synapse-run/demo-out D=$HOME/synapse-run/demo-out/users-and-invites
scripts/demo_narration.sh users-and-invites
cd e2e && DEMO_CONFIRM=1 DEMO_ROSTER=$PWD/../secrets/demo-roster.md perl -e 'alarm 480; exec @ARGV' npx playwright test -c demo/playwright.config.mjs --headed demo/users-and-invites.spec.mjs
cd .. && node scripts/check_demo_gaps.mjs $D
node scripts/demo_narrated_mux.mjs $D $D/users-and-invites-demo.mp4 --seat admin=$D/admin.webm --seat supervisor=$D/supervisor.webm
python3 scripts/check_demo_assets.py
```

From a worktree, set `DEMO_ROSTER` to the main checkout's roster. Narration clips need the live tts service, so `scripts/demo_narration.sh` runs only with the stack up.

No fixture dry run: this take needs real sign-ins and activation.

## Before recording: UNVERIFIED

- Checked: `node --check` and eslint (recommended rules) on the spec, the narration ids against the spec, `check_demo_assets.py`.
- Not generated: the narration clips (`scripts/demo_narration.sh` needs the live tts service). The first take also checks the line lengths against the real clips.
- Never run live: the spec itself. Selectors and texts come from the console source, not from a run: the Add dialog, the team dialog, the activation form and the sign-in form. The team Select is picked by its label "Team".
