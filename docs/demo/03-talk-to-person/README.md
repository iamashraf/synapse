# Demo 3: talk to a person

Status: the take passes live (the handoff, the desk with its live transcript, and both voices work). The MP4 is committed.

A caller phones the "Talk to a person" line. The assistant puts the call in the queue, and a staff member who is Ready on the agent desk takes the call and talks to the caller. Staff end the call and save a wrap-up. The video carries both voices.

## Use case

- Who: a fictional bank customer who wants a human, and a staff member on the agent desk.
- Goal: reach a person.
- Why it matters: the assistant hands off cleanly and goes quiet when the person joins.

No one is verified in this demo. The `person` line has no bank tools, so there is no persona, no keypad and no one-time code.

## What the handoff carries

- The offer on the desk shows the priority, the reason (what the assistant chose: `asked_for_person`, `complaint` or `cannot_help`), the trigger (`caller_request`) a summary and a badge with the caller's tier. The spec asserts the reason, trigger, summary and badge, and captions the reason and summary.
- For a voice request with no worker attachment, call-state builds one: the tier label (`not verified`, `verified: voice` or `verified: keypad`) and one fixed sentence from the reason (plus "A card was frozen on this call." when one was). No caller text, name or number. Here the badge reads `not verified`, because the person line has no verify tool.
- After Accept, the staff member sees the live transcript, which holds what was said so far. Staff must ask the caller again what it is about, as the spec does.

Not shown: the badge after Accept (the accept answer carries no tier). On the `main` line a caller who verified on the keypad before asking for a person would show `verified: keypad` on the offer.

## Flow

1. Staff sign in to the agent desk (`/desk`, user `demo-agent-1`) and set the status to Ready.
2. The caller opens the page, picks "Talk to a person" on the "Call us" tab and presses "Call us". The assistant says its fixed greeting.
3. The caller says they want a person. The assistant says it is getting someone. The page shows "Waiting for a person".
4. The desk shows a "Voice call offer". Staff press "Accept", then "Join audio" at once. The page shows "{name} has joined the call".
5. Staff and caller talk. The assistant stays silent and makes no model calls.
6. Staff press "End call", pick "Resolved" and save the wrap-up. The caller page shows "Call ended".

## Run it

The live stack must be up with human handoff on (`ESCALATION_HUMANS=1`, set in `deploy/compose.demo.yaml`), queue `general` open, and `demo-agent-1` free of other calls. No reseed is needed.

```sh
# 1. WAVs: caller in am_michael, staff in am_adam (STAFF_VOICE changes it)
DEMO_SET=person PKI_DIR=<repo>/.pki/live/agent-client scripts/demo_caller_wavs.sh results/demo-out/wav-person
# 2. the take (headed, from e2e/)
cd e2e && DEMO_CONFIRM=1 DEMO_WAVS=../results/demo-out/wav-person npx playwright test -c demo/playwright.config.mjs --headed demo/03-talk-to-person.spec.mjs
# 3. mux each side (the spec prints both lines), then join them
scripts/demo_join.sh results/demo-out/demo-03/caller.webm results/demo-out/demo-03/staff.webm docs/demo/03-talk-to-person/talk-to-person-demo.mp4
```

The spec refuses without `DEMO_CONFIRM=1` and prints no secret. Sign-in uses the roster (`DEMO_ROSTER`). Output goes to `$DEMO_OUT/demo-03/`: `caller.webm`, `staff.webm`, `call-audio.*` (caller side, holds all voices), `call-audio-staff.*`, screenshots. Do not commit them. Commit only the combined MP4 (at most 2 MB, see [the demo rules](../README.md)).

Audio works as in [demo 2](../02-call/README.md#how-the-audio-works): each context has its own mixer, microphone and sync marker.

## Dry run first

Run once with nobody Ready (skip step 1 by hand). The expected result is the greeting, the caller line, then the fixed "no one free" line and the end of the call. That proves the voice path before a staff member is involved.

## Known gaps (seen live)

- A voice-only caller page has no event stream, so it shows no "Waiting for a person", "has joined the call" or "Call ended". The spec does not assert them. The voices and the desk carry the story.
- Both recordings span the whole call and each audio track holds all voices. The combined video is the caller recording to the offer, then the staff recording, over the caller audio (ffmpeg trim at the offer, about 18 s, 10 fps, crf 30; not `demo_join.sh`). The spec ends with staff set to Offline, so the next take starts clean.

## Was unverified before the first live run

- The whole voice handoff to a browser desk. This has not been seen working.
- Whether the live stack runs with `ESCALATION_HUMANS=1`, and whether routing is in offer mode.
- Whether call-state sends the "Waiting for a person" and "has joined the call" frames for a voice call.
- WebAudio hears the remote tracks and livekit accepts the replaced microphone, on both the :8901 and the desk page.
- The desk selectors: heading "Agent desk", button "Ready", `desk-offer`, "Accept", "Join audio", "You are on the call.", "End call", "How did it end", "Save wrap-up".
- The 15 second window: staff must join audio quickly. The spec clicks "Join audio" right after "Accept".
- Whether the caller page shows "Call ended" when staff end the call.
- Which Kokoro voice reads well for staff (`am_adam` is a guess).
