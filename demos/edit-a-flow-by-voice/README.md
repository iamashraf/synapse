# Edit a flow by voice

> Status: not recorded, and blocked live like [build-a-flow-by-voice](../build-a-flow-by-voice/README.md#before-recording). The spec and narration are written; no take or dry run has run.

In a new builder chat the admin asks, by voice, for a hand-off after two turns on the flow that [build-a-flow-by-voice](../build-a-flow-by-voice/GUIDE.md) made. The proposal lists only that change and voice mode saves it. Then "Undo that." and the draft is back as it was. Nothing is published. One seat, about 2 minutes, 13 narrated lines.

## What it shows

| Step | On screen | Function ids |
|---|---|---|
| The change | The spoken request as a "You" message; "Proposed change to hours_line" with only the changed paths (Was / Now) | G7 |
| Saved | "Saved as draft"; the draft revision goes up | G7 |
| Undo | "Undo that." as a "You" message; a second proposal, the reverse change, saved | G7 |
| Review | Review draft: "Draft hours_line", the newest "Revision N" | G7 |

The spec checks: the transcript holds "two turns" and then "undo"; the first proposal is an edit of the saved draft (its base revision is the draft's), with no issues; the draft revision rises and its body changes; the second proposal is a new one and is saved; Review draft shows the newest revision. The draft being back to its first body is a soft check (`expect.soft`): the model writes the reverse change.

## What it does not show

- The Undo this change button on the card. The undo here is spoken; the button sends the same kind of chat turn.
- A published version. Publishing is in [republish-a-flow-by-voice](../republish-a-flow-by-voice/GUIDE.md).

## Seats and logins

| Seat | Login (from `secrets/demo-roster.md`) | Window |
|---|---|---|
| Admin | `demo-admin-sup` | Console `/builder` |

## Prerequisites

- Everything in [build-a-flow-by-voice](../build-a-flow-by-voice/README.md#prerequisites), and that demo run first: it writes `$DEMO_OUT/voice-builder-flow.json` (or set `DEMO_BUILDER_FLOW`).
- Clips made: `scripts/demo_narration.sh edit-a-flow-by-voice`.

## State it changes, and clean up

| Change | Lasts | Clean up |
|---|---|---|
| The flow draft: two more revisions, the body back as before (if the undo is exact) | For good | None. Read the draft on Review draft before the next demo |
| One builder chat, two proposals, two turns of model tokens | For good | None |

No tracked `flows/*` file changes.

## Reproduce

```sh
export DEMO_OUT=$HOME/synapse-run/demo-out DEMO_WAVS=$HOME/synapse-run/demo-out/builder-wavs D=$HOME/synapse-run/demo-out/edit-a-flow-by-voice
scripts/demo_narration.sh edit-a-flow-by-voice
cd e2e && DEMO_CONFIRM=1 DEMO_ROSTER=$PWD/../secrets/demo-roster.md perl -e 'alarm 720; exec @ARGV' npx playwright test -c demo/playwright.config.mjs --headed demo/edit-a-flow-by-voice.spec.mjs
cd .. && node scripts/check_demo_gaps.mjs $D
node scripts/demo_narrated_mux.mjs $D demos/edit-a-flow-by-voice/edit-a-flow-by-voice-demo.mp4 --seat admin=$D/admin.webm,$D/call-audio-admin.webm
python3 scripts/check_demo_assets.py
```

The WAVs come from the same `DEMO_SET=builder` run as build-a-flow-by-voice.

## Demo data

Synapse Bank is fictional. A "Demo data" tag stays on screen. The admin's voice is a Kokoro voice, and the narration says so.

## Takes

| Run | Result |
|---|---|
| - | Not recorded yet |

## Before recording

- UNVERIFIED: how the assistant models "after two turns" (likely `max_turns` on the agent step plus a `max_turns` edge to an escalate step). The spec asserts only that the draft changed.
- UNVERIFIED: that "Undo that." alone is enough context for the assistant to reverse its own last proposal in the same chat. If not, the soft check fails and the take shows a partial undo; rehearse first.
- Budget: two turns in one chat must stay under the 60,000-token session cap and each under 8 tool calls (see the build demo's live check).
