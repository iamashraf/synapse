# Chat becomes a call

> Status: not recorded. The spec and `narration.json` are ready; nothing has run against the live stack. Times are filled in after the first accepted take. Expect the first take to be a rehearsal.

A customer starts a chat about their balance, then presses Call instead. On the call the assistant checks the spoken Customer ID against the enrolled voiceprint.

An agent takes the call from a desk offer that carries a summary and the voice tier. A supervisor opens the call and listens in. Three seats in turn, narrated, about 3 to 3.5 minutes: 28 lines (about 145 s with their pauses), four chapter cards, and about 40 s of the assistant and the two people talking.

## Seats

| Seat | Who | Video |
|---|---|---|
| customer | Caller page, Ana Demo (C2001) | `customer.webm` + `call-audio-customer.webm` |
| desk | Agent desk, the agent role | `desk.webm` + `call-audio-desk.webm` |
| supervisor | Console, the supervisor role | `supervisor.webm` + `call-audio-supervisor.webm` |

Each seat is one page load, opened when its part starts. The mux plays them in that order.

The mux does not cut a seat at its last line: a part lasts as long as its video's last changed frame. So the customer and desk seats end on a still card ("Next: ..."), which `mpdecimate` reduces to one held frame. A per-seat end trim in `scripts/demo_narrated_mux.mjs` would make this unnecessary (a shared change, not made here).

## Chapters

| Time | Chapter | Seat | On screen | Function ids |
|---|---|---|---|---|
| tbd | Open | customer | Title cards | |
| tbd | 1 Start in chat | customer | Line "Balance and recent activity", the typed question, the private Customer ID field | CU1, CU2, CU3 |
| tbd | 2 Move to a call | customer | Call instead, "Your chat is kept", the ID asked and said by voice (muted), "confirmed it is you" heard, "Partly verified: Your voice matches." | VO4, VO1, VO2 |
| tbd | 3 A person takes the call | desk | Ready, "No one is waiting for you", the voice call offer: Summary "The caller asked for a person.", badge "verified: voice", Accept, Join audio, both people talk | DK1, DK2, AG6, DK4 |
| tbd | 4 A supervisor listens in | supervisor | Wall row with Type "Chat and call", the call page: Verification voice_verified, the typed chat in the transcript, Listen in, "You are listening. Nobody can hear you.", both people heard, Stop monitoring | SV1, SV2, SV4, PG2 |

The spec asserts every narrated claim: the private field before Call instead, no private field during the call, the voice question after the switch, "confirmed it is you" with no keypad, the pill and "Your voice matches.", the exact Summary and badge, the joined status, the wall row's type, the call page tier, the typed turn before the voice match in one transcript, no customer ID, PIN or last 4 in that transcript, the monitor status, and the supervisor's heard audio rising during the two lines.

### "Call summary" in the plan

The plan row names a call summary. The only summary a screen shows is the desk offer's Summary row (AG6, ADR 0083): the fixed sentence `person_note` writes when the worker attaches none. The assistant's running summary has no screen and is cleared at call end. The call record itself is shown on the call page in chapter 4.

## What it does not show

- A voice that does not match, or the PIN keypad.
- Whisper and take-over (SV4 whisper, SV5).
- The customer's view of the queue: the caller asks for a person off screen, during the desk's wait line.
- Wrap-up: the desk hands back and saves it after the video ends.

## Prerequisites

- The live demo stack (`STACK_DEMO=1`) with `SYNAPSE_CHAT_VERIFY=1` and `ESCALATION_HUMANS=1`.
- The voiceprint store with C2001 enrolled: call-state started with `VOICEPRINT_SEED` and `VOICEPRINT_KEY_FILE` ([Voice enrolment](../reseed-demo-callers.md#voice-enrolment)).
- The `balance` line on `account_line` (v002 live: front door with `verify_caller`, `handoff_human` to the general queue, no freeze tool).
- Two caller WAV sets, both in the enrolled voice (`am_michael`):
  - `PKI_DIR=<main repo>/.pki/live/agent-client scripts/demo_caller_wavs.sh $DEMO_OUT/wav-voice` (needs `id`; make it again after each reseed)
  - `DEMO_SET=person PKI_DIR=... scripts/demo_caller_wavs.sh $DEMO_OUT/wav-person` (needs `person`, `reason`, `thanks`, `staff-hello`, `staff-help`)
- Narration clips: `scripts/demo_narration.sh chat-becomes-a-call`.

## Owner steps

1. Sign the agent role out of the desk everywhere. No agent may be Ready (the spec checks).
2. No live call on the stack (the spec checks).
3. The general queue rings at least 20 s (`DEMO_RING_S`, default 20). The spec refuses if its offer beats do not fit.
4. Take order with `it-remembers-you`: both use Ana Demo. Run this take within the hour after an erase of C2001 (memory writes are fenced), or after `it-remembers-you` is accepted. A voice take after the fence lifts can save facts and make `it-remembers-you` refuse.

## State it changes and cleanup

| Change | Lasts | Cleanup |
|---|---|---|
| One chat-and-call record, one escalation row, one wrap-up (resolved) | For good | None |
| Agent desk set Ready | During the take | The spec hands the call back, saves the wrap-up and proves Offline in `finally` |
| Listen-in audit rows | For good | None |
| Memory for C2001, if the fence is down | 90 days | Owner erases C2001 (see take order) |
| Model calls | | Book them in the demo spend ledger |

No card is frozen and no reseed is needed.

## Muted audio

- The spoken Customer ID: `--mute-tag id` (the caller line tagged `id` in `call-audio-customer.json`).
- After the voice match the assistant may read the balance or account digits on its own. Check `call-audio-customer.webm` by speech-to-text and add one `--mute A-B` per spot. `--mute` applies to every seat on its own clock, so check the desk and supervisor tracks at the same times.

## Reproduce

```sh
export DEMO_OUT=$HOME/synapse-run/demo-out D=$HOME/synapse-run/demo-out/chat-becomes-a-call
scripts/demo_narration.sh chat-becomes-a-call
cd e2e && DEMO_CONFIRM=1 DEMO_ROSTER=$PWD/../secrets/demo-roster.md perl -e 'alarm 1500; exec @ARGV' npx playwright test -c demo/playwright.config.mjs --headed demo/chat-becomes-a-call.spec.mjs
cd .. && node scripts/check_demo_gaps.mjs $D
node scripts/demo_narrated_mux.mjs $D demos/chat-becomes-a-call/chat-becomes-a-call-demo.mp4 --mute-tag id \
  --seat customer=$D/customer.webm,$D/call-audio-customer.webm --seat desk=$D/desk.webm,$D/call-audio-desk.webm \
  --seat supervisor=$D/supervisor.webm,$D/call-audio-supervisor.webm
python3 scripts/check_demo_assets.py
```

From a git worktree, set `DEMO_CALLERS` and `DEMO_ROSTER` to the main checkout's files.

## Unverified until the first take

- The chat on the balance line opening the private Customer ID field after a balance question.
- The voice question right after Call instead on this line (the j2 fix in `switch_to_voice`), and the match on it.
- The handoff to a person from the voice call after the match, and the offer's Summary and badge text.
- The supervisor's LiveKit join from the console page and its heard audio.
- Each seat's mux: three mixer seats, the first two ending on a still card (see Seats).
