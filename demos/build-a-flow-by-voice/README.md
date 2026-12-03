# Build a flow by voice

> Status: not recorded, and blocked live (see [Before recording](#before-recording)). The spec and narration are written; no take or dry run has run. Times are filled in after the first accepted take.

An admin speaks one request in the chat of the flow workspace (`/builder/flows/<name>`: canvas beside chat). Local Whisper writes it down, the assistant proposes a whole new flow, voice mode saves it as a draft, and Test draft in Workflows checks it. Nothing is published. One seat, about 2 minutes, 14 narrated lines.

## What it shows

| Step | On screen | Function ids |
|---|---|---|
| Voice on | The workspace of a flow with no draft yet ("No draft yet"), Start voice input, the status "Listening" | G7 |
| The request | The admin's spoken request as a "You" message in the chat | G7 |
| Saved | Voice mode saves each valid proposal for this flow: the canvas redraws, the label reads "Draft rev N", the card ("Proposed change to hours_line", the name the admin spoke) sits under "Saved (1)" | G7 |
| The whole flow | The canvas, step by step, as stored | G7 |
| Test | The Main menu's Workflows, then the flow's page `/workflows/flow/<name>`: Test draft, "No problems found.", "No versions yet" | G9 |

The spec checks every narrated claim before its line: the transcript holds the spoken flow name, the proposal is that new flow (no base revision, the name the admin spoke, which did not exist) with no issues, the API says it was saved, the canvas shows "Draft rev N" and the draft exists, Test draft finds no problems, and no version exists. The workspace card has no status label and is saved within seconds, so the camera shows the canvas redraw and then the card under Saved.

## What it does not show

- The assistant's sandbox tool. `sandbox.run`, `tags.read` and `bindings.read` are not wired in the studio service (`synapse/studio/service.py` builds `LocalPort` without `jobs`, `knowledge` or `bindings`); the test is the Workflows Test draft click.
- The assistant's gate request. `gate.request` stages a row, but the console has no route or screen to confirm it. Publishing and the gate are clicks in [republish-a-flow-by-voice](../republish-a-flow-by-voice/GUIDE.md).
- A call through the flow. No line is bound.

## Seats and logins

| Seat | Login (from `secrets/demo-roster.md`) | Window |
|---|---|---|
| Admin | `demo-admin-sup` | Console `/builder/flows/<name>` (by address, off camera), then `/workflows/flow/<name>` by the Main menu |

## Prerequisites

- The live stack with the `studio-assistant` profile and the ant login (`STACK_DEMO=1 STUDIO_USE_ANT_LOGIN=1`), under `STACK_MTLS=1`.
- The `stt-relay` container running, and host Whisper started after cdb0af0f (2026-11-29), whose STT route policy lets the `console` identity transcribe.
- WAVs: `DEMO_SET=builder scripts/demo_caller_wavs.sh $DEMO_WAVS` (Kokoro am_adam, 1.2 s of silence after each line).
- Clips made: `scripts/demo_narration.sh build-a-flow-by-voice`.

## State it changes, and clean up

| Change | Lasts | Clean up |
|---|---|---|
| A studio flow draft (`hours_line`, the name the admin spoke) | For good (the studio keeps it) | None needed. It is never published here and no line uses it |
| One builder chat, one proposal, about 40k model tokens on `demo-admin-sup` | For good | None |
| `$DEMO_OUT/voice-builder-flow.json` (the flow name) | Until deleted | Read by the next two demos |

Tracked `flows/*` is not touched: studio objects live in the studio volumes (`studio-data`, `studio-published`), not in `flows/`.

## Reproduce

```sh
export DEMO_OUT=$HOME/synapse-run/demo-out DEMO_WAVS=$HOME/synapse-run/demo-out/builder-wavs D=$HOME/synapse-run/demo-out/build-a-flow-by-voice
DEMO_SET=builder PKI_DIR=$PWD/.pki/live/agent-client scripts/demo_caller_wavs.sh $DEMO_WAVS
scripts/demo_narration.sh build-a-flow-by-voice
cd e2e && DEMO_CONFIRM=1 DEMO_ROSTER=$PWD/../secrets/demo-roster.md perl -e 'alarm 720; exec @ARGV' npx playwright test -c demo/playwright.config.mjs --headed demo/build-a-flow-by-voice.spec.mjs
cd .. && node scripts/check_demo_gaps.mjs $D
node scripts/demo_narrated_mux.mjs $D demos/build-a-flow-by-voice/build-a-flow-by-voice-demo.mp4 --seat admin=$D/admin.webm,$D/call-audio-admin.webm
python3 scripts/check_demo_assets.py
```

From a worktree, set `DEMO_CALLERS` (the WAV maker checks the file exists) and `DEMO_ROSTER` to the main checkout's files. There is no fixture run.

Retake: the studio keeps every flow, so a retake needs a new name. Use one plain word (`BUILDER_FLOW_WORDS=concierge`): the model shortens or Whisper merges multi-word names, and the workspace saves only the flow it was opened on. Export `BUILDER_FLOW_WORDS="opening hours line"` for both the WAVs and the spec: the spec expects the flow the WAV names (`opening_hours_line`) and refuses before any spend if it exists.

## Demo data

Synapse Bank is fictional. A "Demo data" tag stays on screen. The admin's voice is a Kokoro voice, and the narration says so.

## Takes

| Run | Result |
|---|---|
| - | Not recorded yet |

## Before recording

Live check, 2026-11-30 (`demo-admin-sup`, the running console and studio):

- Works: a typed read-only builder turn ("What flows exist?"): ant login, model call, reply. The mic shim feeds the builder; voice input listens and cuts the utterance.
- Blocked: `POST /api/studio/chat/transcribe` answered 503 ("Missed that: voice input is not available right now"). The `stt-relay` container does not exist on the live stack. Host Whisper (pid started 2026-11-22) also predates the policy that allows the `console` identity: a direct check as `console` got "identity not allowed". Owner: start `stt-relay` and restart Whisper.
- Blocked: the typed version of this request ended the chat with "I have reached my limit for this chat". The assistant spent all 8 tool calls of the turn (`turn_tool_calls`) on reads: `catalogue.read`, four `blocks.read`, then `tags.read` and `bindings.read` (both `state`: not wired) and `flows.read`, and never reached `draft.propose`. The session used 33,977 of its 60,000 tokens. A cap hit ends the chat. Owner decision: raise the turn cap, or stop offering the unwired tools.
- UNVERIFIED: the workspace selectors live (no live spec has driven it), that the Workflows list shows the new flow for the link `Open <name>` without a filter, and that the canvas fits the whole flow in view.
- UNVERIFIED: Whisper's text for the WAV ("hours line"), the name the assistant picks, the proposal card's selectors live, and whether Test draft passes for a model-written flow.
- The daily cap is 200,000 tokens per admin: about four takes of this demo a day on one seat.
