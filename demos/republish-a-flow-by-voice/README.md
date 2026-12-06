# Republish a flow by voice

> Status: not recorded, and blocked live like [build-a-flow-by-voice](../build-a-flow-by-voice/README.md#before-recording). The spec and narration are written; no take or dry run has run.

The draft from the two voice demos goes live as v1 by clicks: Test draft, Publish, Run gate, Promote to test, Promote to live with the typed password. One spoken change then becomes v2 the same way, and a rollback to v1 makes v3, which goes live again. Voice only describes changes. Every gate, promotion and rollback is a click, and going live asks for the password each time, by design. One seat, about 3.5 minutes, 17 narrated lines.

## What it shows

| Step | On screen | Function ids |
|---|---|---|
| v1 | Workflows `/workflows/flow/<name>`: Test draft "No problems found.", Publish "Published v1.", the v1 row | G9 |
| Gate and test | Actions for v1: Run gate "Gate passed on v1.", Promote to test "v1 is in test." | G9 |
| Live | Promote to live, the "Confirm it is you" password dialog (dots), "v1 is live in the studio." | G9 |
| A spoken change | The flow workspace (`/builder/flows/<name>`: canvas beside chat, reached by Builder chat, the flow list, the flow and Edit with assistant), voice on; the canvas redraws and the label reads "Draft rev N"; the card "Proposed change to hours_line" is saved | G7 |
| v2 | Test, Publish v2, gate, test, live with the password; v1 "Retired" | G9 |
| Roll back | Actions for v1: Roll back to this, "Rolled back: v3 is a new candidate."; v3 gate, test, live with the password; v2 "Retired" | G9 |

The spec checks each confirmation text before its line, the transcript holds "three turns", the proposal for the flow has no issues, the API says it was saved and the canvas shows "Draft rev N", and the row states (Retired, Live) at the end. If an action is disabled (for example a change that needs a second admin's approval), the spec stops with the reason.

## What it does not show

- A spoken gate, promotion or rollback. These are clicks; the assistant's `gate.request` has no confirm screen in the console.
- A call through the flow. No line is bound to it.
- An approval by a second admin. UNVERIFIED whether a new flow raises risk enough to need one.

## Seats and logins

| Seat | Login (from `secrets/demo-roster.md`) | Window |
|---|---|---|
| Admin | `demo-admin-sup`. Its password is typed into the step-up dialog from the roster; it is never printed | Console `/workflows/flow/<name>`, `/builder/flows/<name>` |

## Prerequisites

- Everything in [build-a-flow-by-voice](../build-a-flow-by-voice/README.md#prerequisites); the flow from that demo (`$DEMO_OUT/voice-builder-flow.json` or `DEMO_BUILDER_FLOW`) with no versions yet.
- [edit-a-flow-by-voice](../edit-a-flow-by-voice/GUIDE.md) run, or not: v1 is the draft as it is now.
- Clips made: `scripts/demo_narration.sh republish-a-flow-by-voice`.

## State it changes, and clean up

| Change | Lasts | Clean up |
|---|---|---|
| Versions v1 and v2 retired, v3 live, in the studio and its signed bundle (`studio-published`, read by call-state within about 5 s) | For good | Retire v3 on its Actions menu if wanted |
| Audit rows for publish, gate, promote, rollback; one builder chat | For good | None |

No tracked `flows/*` file changes: the studio writes only its own volumes.

## Reproduce

```sh
export DEMO_OUT=$HOME/synapse-run/demo-out DEMO_WAVS=$HOME/synapse-run/demo-out/builder-wavs D=$HOME/synapse-run/demo-out/republish-a-flow-by-voice
scripts/demo_narration.sh republish-a-flow-by-voice
cd e2e && DEMO_CONFIRM=1 DEMO_ROSTER=$PWD/../secrets/demo-roster.md perl -e 'alarm 900; exec @ARGV' npx playwright test -c demo/playwright.config.mjs --headed demo/republish-a-flow-by-voice.spec.mjs
cd .. && node scripts/check_demo_gaps.mjs $D
node scripts/demo_narrated_mux.mjs $D demos/republish-a-flow-by-voice/republish-a-flow-by-voice-demo.mp4 --seat admin=$D/admin.webm,$D/call-audio-admin.webm
python3 scripts/check_demo_assets.py
```

Retake: a flow with versions is refused. Run the build demo again with a new name (its README, Retake), then this one with the same `DEMO_BUILDER_FLOW`.

## Demo data

Synapse Bank is fictional. A "Demo data" tag stays on screen. The admin's voice is a Kokoro voice, and the narration says so.

## Takes

| Run | Result |
|---|---|
| - | Not recorded yet |

## Before recording

- OWNER GO: promote to live writes the studio's signed bundle, which call-state reads. No line is bound to the new flow, so no caller should reach it, but the live effect of a studio flow on call-state is not verified (the promote dialog says "Calls do not use studio versions yet"). Take it in an owner-chosen window.
- UNVERIFIED: every Workflows selector live (they come from `WorkflowDetailScreen.test.tsx` on the fixture). Version labels are `v1`, rows `wf-version-v001`.
- UNVERIFIED: whether Roll back to v1 asks for the password ("Going back to the version this one replaced needs your password again"). The spec types it when the dialog shows.
- UNVERIFIED: whether the gate passes for a model-written flow, and whether going live needs an approval.
- Length: three promotions make this the longest builder demo. If the take runs long, cut the v2 gate and test into one narrated line (already one `show`).
