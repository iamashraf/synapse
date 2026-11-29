# Lost card by voice

> Status: authored 2026-11-28, not recorded yet. No live dry run. See Before recording.

A caller reports a lost debit card on a voice call. The voiceprint check gives "Partly verified". A "yes" spoken while the freeze question still plays is not taken as an answer, and the yes after the question freezes the card.

Plan row CX03. Function ids VO1, VO2, VO6 (VO5 heard, not claimed). Estimated length 2:00.

## Seats

| Seat | Who | Video |
|---|---|---|
| customer | Caller page, Ana Demo (C2001), WAVs as the microphone | `customer.webm` + `call-audio-customer.webm` |
| supervisor | Console, the supervisor role, the ended call's page | `supervisor.webm` |

Each seat is one page load, opened when its part starts. The mux plays them in that order.

## Chapters (planned)

| Chapter | Seat | On screen and heard | Function ids |
|---|---|---|---|
| Open | customer | Title cards, "synthetic voice" | |
| 1 Call and prove who you are | customer | Line "Lost or stolen card", Call us, "On a call", greeting, "Hi, I lost my debit card.", the ID by voice (muted), "We have confirmed it is you.", "Partly verified" | VO1, VO2 |
| 2 Read back first | customer | "I'll freeze your debit card ending (four digits, muted). Shall I go ahead?", a "Yes." over its first words, silence, "Yes, freeze it.", "Done. Your debit card ending (muted) is now frozen.", End call | VO6 |
| 3 On the record | supervisor | Verification voice_verified, the read-back and one yes in the transcript, Account actions: Freeze read back, Caller confirmed the freeze, Card frozen | SV2 |

The spec asserts every narrated claim through the console API: the voice match line, the pill, no keypad, the confirm step before the early yes, that the early yes ends while the assistant is still speaking, no caller "yes" in the transcript and no `confirm_freeze` row until the real yes, then three Done rows, one caller yes in the whole call, and "is now frozen". It also checks that the ID and the last 4 (as digits or words) are not in the call page's transcript.

## What it does not show

- That a voice match is safe against a recording or a cloned voice. There is no anti-spoofing: the enrolled and the calling voice are the same synthetic voice.
- A human voice. A real voice never matches Ana Demo's print and lands on the keypad (see `pin-on-the-keypad`).
- That the lines are spoken by code and not the model. Nothing on screen proves it.
- An unfreeze. The bank has none.
- A transcript on the caller page. A voice call has no event stream there; the words are heard and read on the supervisor page.

## State needed

- The live demo stack (`STACK_DEMO=1`) with `SYNAPSE_VOICE_AS_STRONG=1`, the C2001 voiceprint loaded ([Voice enrolment](../reseed-demo-callers.md#voice-enrolment)).
- `SYNAPSE_VOICE_ENROL` NOT set (it changes the block step and offers enrolment on voice calls). Record this before `forget-my-voice`.
- C2001's debit card active. A take that froze it needs an owner reseed first.
- No live call on the stack (the spec checks).

## Caller lines

All from the existing default set of `scripts/demo_caller_wavs.sh` (voice `am_michael`, the enrolled voice). No new line is needed.

| File | Text | Use |
|---|---|---|
| `lost.wav` | Hi, I lost my debit card. | first turn |
| `id.wav` | Ana Demo's ID, one character at a time | voice check (muted) |
| `freeze.wav` | Please freeze my debit card. | only if the agent asks first |
| `yes.wav` | Yes. | the early yes, over the read-back |
| `yes-freeze.wav` | Yes, freeze it. | the answer after the read-back |

```sh
PKI_DIR=<main repo>/.pki/live/agent-client scripts/demo_caller_wavs.sh $DEMO_OUT/wav-voice
```

Make `id.wav` again after each reseed.

## Owner steps

1. No live call, nobody waiting. No agent need be Ready.
2. After the take: erase C2001 on `/admin/privacy` (superuser), then `DEMO_RESEED_CONFIRM=1 scripts/demo_reseed.sh` ([reseed](../reseed-demo-callers.md)). The card stays frozen otherwise.
3. Take order (plan batch B4): after `chat-becomes-a-call`, before `forget-my-voice`.

## State it changes and cleanup

| Change | Lasts | Cleanup |
|---|---|---|
| C2001's debit card frozen | For good | Owner erase and reseed |
| One voice call record, audit rows, three action rows | For good | None |
| Memory for C2001, if no erase fence is up | 90 days | Owner erase |
| Model calls (about 4 to 6) | | Book them in the demo spend ledger |

## Muted audio

- The spoken Customer ID: `--mute-tag id`.
- The card's last four, said twice by code: in the read-back and in the frozen line. With `SYNAPSE_VOICE_AS_STRONG=1` a voice match passes `card.last4` (`callstate/app.py`, `specialists.py` `MIN_TIER`), so `lines._card_words` says "ending" and four digit words. Find both by speech-to-text of `call-audio-customer.webm` and add one `--mute A-B` per spot, on the digit words only: the early "Yes." sits in the read-back's first words and must stay audible.
- Any other digits the agent says on its own: the same way.

## Reproduce

```sh
export DEMO_OUT=$HOME/synapse-run/demo-out D=$HOME/synapse-run/demo-out/lost-card-by-voice
scripts/demo_narration.sh lost-card-by-voice
cd e2e && DEMO_CONFIRM=1 DEMO_ROSTER=$PWD/../secrets/demo-roster.md perl -e 'alarm 900; exec @ARGV' npx playwright test -c demo/playwright.config.mjs --headed demo/lost-card-by-voice.spec.mjs
cd .. && node scripts/check_demo_gaps.mjs $D
node scripts/demo_narrated_mux.mjs $D demos/lost-card-by-voice/lost-card-by-voice-demo.mp4 --mute-tag id \
  --seat customer=$D/customer.webm,$D/call-audio-customer.webm --seat supervisor=$D/supervisor.webm
python3 scripts/check_demo_assets.py
```

From a git worktree, set `DEMO_CALLERS` and `DEMO_ROSTER` to the main checkout's files. There is no fixture run: the caller page has no fixture for a voice call.

## Before recording

Every check before the real yes is a hard check; from `yes-freeze` on, every check is soft (`expect.soft`), so a locator miss after the freeze still finishes the take. A rehearsal that stops before the yes would prove every UNVERIFIED item below without freezing the card (plan question Q3).

UNVERIFIED from source. Check on the first rehearsal. Only C2001 is enrolled, so a full rehearsal freezes her card too: reseed before the take.

- The direct voice path (Call us first, no chat) on the lost card line: `verify_caller` then `ASK_CUSTOMER_ID`. Only the chat-then-call path is proven live.
- The live binding of "Lost or stolen card". This worktree's `flows/` is a stale copy; the guide names v005. The spec needs `verify_caller` on the front door and `request_freeze` on the lost card step.
- Whether the lost card agent asks first or reads the freeze back at once. The spec handles both (`freeze.wav`).
- The overlap timing. The spec plays `yes.wav` 0.6 s after the remote audio rises once the call is on the confirm step (wait and play in one page call, so `slowMo` adds no delay). If the model speaks before calling the tool, that audio may be the model and not the read-back. Listen to the take: the "Yes." must sit inside the read-back's first words.
- That the console masks the spoken last four on the call page (`guard.mask_display` withholds a card's last four "in any written or spoken form"). The spec checks the digits and the digit words are not in the page's transcript.
- The call page shows the caller's "Yes, freeze it." as one turn matching `/yes .* freeze/`.

## Takes

| Run | Result |
|---|---|
| none | not recorded yet |
