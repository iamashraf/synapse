# PIN on the keypad

> Status: authored 2026-11-28, not recorded yet. No live dry run. Needs one new caller line first. See Before recording.

A caller with no voiceprint says their Customer ID by voice. The voice check fails, the PIN keypad opens by itself, and the caller types the PIN. It is never spoken, and the caller is verified.

Plan row CX04. Function ids VO3 (VO5 heard, not claimed). Estimated length 1:30 (the plan's 1:15 does not fit three voice tries and the 45-word keypad line).

## Seats

| Seat | Who | Video |
|---|---|---|
| customer | Caller page, Bo Demo (C2002), WAVs as the microphone | `customer.webm` + `call-audio-customer.webm` |
| supervisor | Console, the supervisor role, the ended call's page | `supervisor.webm` |

## Chapters (planned)

| Chapter | Seat | On screen and heard | Function ids |
|---|---|---|---|
| Open | customer | Title cards, "synthetic voice, not enrolled" | |
| 1 The voice check fails | customer | Line "Balance and recent activity", Call us, "What is my balance, please?", the ID said three times (muted), "That didn't match" twice, "I couldn't verify you by voice." and the keypad steps | VO3 |
| 2 The PIN on the keypad | customer | "Enter your PIN on this keypad" opens by itself, "These keys go straight to the bank", ID and last 4 as dots, PIN as dots only, Send PIN, "We have confirmed it is you", "Done.", End call | VO3 |
| 3 On the record | supervisor | Verification strong_verified, Refused attempts: Voice match rows, the give-up line in the transcript | SV2 |

The spec asserts: the voice question, each try refused, the give-up line, the status still "Not yet verified", the pad opening without a click, password fields, the dots' label "N digits entered" with no digit shown, the pad closing with no "That PIN did not match", the pill, no PIN in the page text, an assistant turn after "Done.", the tier, the Voice match rows and the give-up line on the call page, and no ID, PIN or last 4 in the transcript.

## What it does not show

- Why the voice did not match. On screen it is only "That didn't match". Bo Demo has no voiceprint; the reason is never shown to the caller.
- A wrong PIN ("That PIN did not match"). Three wrong PINs lock the customer.
- The balance. Bo Demo has no accounts; whatever the assistant says after "Done." is not narrated.
- That the PIN never leaves the browser. It goes to the bank (call-state), not to the chat, the assistant or staff.

## State needed

- The live demo stack (`STACK_DEMO=1`). `SYNAPSE_VOICE_ENROL` NOT set.
- C2002 with a PIN and a debit card in the seed file (`demo_seed.py` seeds both). C2002's PIN count below 3.
- No live call on the stack (the spec checks).

## Caller lines

Make the set with Bo Demo's ID, in a voice other than Ana Demo's enrolled one:

```sh
VOICE=am_adam DEMO_PERSONA='Bo Demo (DOB check fails)' PKI_DIR=<main repo>/.pki/live/agent-client scripts/demo_caller_wavs.sh $DEMO_OUT/wav-voice-bo
```

| File | Text | From |
|---|---|---|
| `balance.wav` | What is my balance, please? | NEW line: not in `scripts/demo_caller_wavs.sh` yet (a wanted change: one `printf ... \| speak balance` in the default set) |
| `id.wav` | Bo Demo's ID, one character at a time | the default set |
| `done.wav` | Done. | the default set |

Until `balance` is added, set `DEMO_ASK_WAV` to another 16 kHz mono WAV of the same question.

## Owner steps

1. No live call, nobody waiting. No agent need be Ready.
2. Take order (plan batch B3): before `failed-check-and-unlock` (CX05), which locks C2002.

## State it changes and cleanup

| Change | Lasts | Cleanup |
|---|---|---|
| One voice call record, audit rows, voice and handoff refusal rows | For good | None |
| C2002's PIN failure count | Reset to 0 by the right PIN | None |
| Memory for C2002, if no erase fence is up | 90 days | Owner erase if a later take needs it clean |
| Model calls (about 3 to 5) | | Book them in the demo spend ledger |

No card changes. The voice tries move no failure counter: C2002 has no voiceprint (`callstate/app.py` `voice_verify` counts only a consented template).

## Muted audio

- The spoken Customer ID, three times: `--mute-tag id`.
- Check `call-audio-customer.webm` by speech-to-text for any digits the assistant says after "Done." (a balance). Add one `--mute A-B` per spot.

## Reproduce

```sh
export DEMO_OUT=$HOME/synapse-run/demo-out D=$HOME/synapse-run/demo-out/pin-on-the-keypad
scripts/demo_narration.sh pin-on-the-keypad
cd e2e && DEMO_CONFIRM=1 DEMO_ROSTER=$PWD/../secrets/demo-roster.md perl -e 'alarm 900; exec @ARGV' npx playwright test -c demo/playwright.config.mjs --headed demo/pin-on-the-keypad.spec.mjs
cd .. && node scripts/check_demo_gaps.mjs $D
node scripts/demo_narrated_mux.mjs $D demos/pin-on-the-keypad/pin-on-the-keypad-demo.mp4 --mute-tag id \
  --seat customer=$D/customer.webm,$D/call-audio-customer.webm --seat supervisor=$D/supervisor.webm
python3 scripts/check_demo_assets.py
```

From a git worktree, set `DEMO_CALLERS` and `DEMO_ROSTER` to the main checkout's files. There is no fixture run.

## Before recording

UNVERIFIED from source:

- The `balance` caller line is made by `scripts/demo_caller_wavs.sh` (with `id`, `done`); not yet run live.
- The seed file's label for C2002 is `Bo Demo (DOB check fails)` (from `demo_seed.py` `_PLAN`); `keypadPersona` and `demo_caller_wavs.sh` match it exactly.
- The direct voice path on the balance line (Call us first, no chat) asks `ASK_CUSTOMER_ID`. Only the chat-then-call path is proven live.
- The live binding of "Balance and recent activity" (this worktree's `flows/` is stale).
- Key presses on the focused Send PIN button reach the pad (`ui/Keypad.tsx` handles keydown on the keys' container). No spec has typed a PIN this way.
- That the transcript has no caller turn for the ID tries. The voice step raises StopResponse on each, and the transcript is written from `conversation_item_added` (`workers/agent.py`), so none is expected.
- The keypad on a voice call sets the tier to strong_verified and the pill follows within about 3 s.

## Takes

| Run | Result |
|---|---|
| none | not recorded yet |
