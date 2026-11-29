# Rate the call

> Status: not recorded. The spec and narration are written; no live take has run.

After a call, the customer rates it from 1 to 5 and can add a note, right on the help page. A short browser call on "Branch hours and fees" ends, the form "How was this call?" appears, and the page confirms "Thank you. Your feedback is sent." One seat, about 1 minute (plan: 0:45), 13 narrated lines.

## What it shows

| Chapter | Seat | On screen | Function ids |
|---|---|---|---|
| Open | Customer | Title card | |
| 1 A short call | Customer | Radio "Branch hours and fees"; Call us; "On a call"; the assistant's greeting (heard); End call; "Call ended" and "Call length 00:mm." | VO1 |
| 2 Rate the call | Customer | "How was this call?" with 1 Poor to 5 Excellent; 5 picked; a note typed; the hint "This note is saved with your feedback. Do not include account numbers, dates of birth or codes."; Send feedback; "Thank you. Your feedback is sent."; "Start a new call" | CU11 |

The spec asserts each narrated claim before its line: the radio checked, "On a call", the greeting heard and over, "Call ended" and the call length, the five scale words, the rating checked, the note in the box, the hint text, the thank-you status and "Start a new call".

## What it does not show

- Staff reading the feedback. No console screen shows it.
- The note being masked before it is stored. Call-state and the gateway mask it (`synapse/customer/app.py` `send_feedback`), but no screen shows that.
- The 500-character limit on the note. The box stops at 500 (`maxLength`), with no counter on screen.
- Feedback after a chat. A chat that ends shows "Chat ended" and no form.
- Anything the caller says. The microphone is silent: the call holds only the greeting.

## Seats and logins

| Seat | Login | Window |
|---|---|---|
| Customer | None. No caller id | Customer page |

## State it needs

- The live demo stack with the voice path warm (LiveKit, Kokoro, Whisper).
- The line "Branch hours and fees" (`general_line`; its front door opens with the fixed greeting).
- Nobody else on a call while the take runs, so the greeting is heard at once.
- Clips made: `scripts/demo_narration.sh rate-the-call`.

## State it changes

| Change | Lasts | Clean up |
|---|---|---|
| One voice call record | For good | None |
| One feedback event (rating, masked note) in call-state, one row in the gateway's `feedback.jsonl` | For good | None |

No caller id is used and no bank row changes. The demo can be repeated at any time.

## Reproduce

```sh
export DEMO_OUT=$HOME/synapse-run/demo-out D=$HOME/synapse-run/demo-out/rate-the-call
scripts/demo_narration.sh rate-the-call
cd e2e && DEMO_CONFIRM=1 perl -e 'alarm 360; exec @ARGV' npx playwright test -c demo/playwright.config.mjs --headed demo/rate-the-call.spec.mjs
cd .. && node scripts/check_demo_gaps.mjs $D
node scripts/demo_narrated_mux.mjs $D $D/customer.webm demos/rate-the-call/rate-the-call-demo.mp4 --call $D/call-audio.webm
python3 scripts/check_demo_assets.py
```

There is no offline dry run: the customer page has no fixture for a voice call.

## Demo data

Synapse Bank is fictional. A "Demo data" tag stays on screen. The browser's test devices show as "Test microphone" and "Test speaker". The note holds no private details.

## Chapters

| Time | Chapter |
|---|---|
| tbd | A short call |
| tbd | Rate the call |

## Takes

| Run | Result |
|---|---|
| - | Not recorded yet |

## Before recording

- UNVERIFIED live: the audio mixer (`e2e/demo/audio-mixer.mjs`) on this line. It ran in the recorded `chat-becomes-a-call`, but not on a call started with Call us.
- UNVERIFIED: the greeting is the fixed line ("Hello, you're through to Synapse Bank. How can I help today?", `synapse/workers/lines.py` `GREETING`) with no model call. The spec waits for any remote sound after Call us, then 1.5 s of quiet.
- UNVERIFIED: the call is ended before the assistant's idle prompt. The spec ends it about 5 s after the greeting.
- UNVERIFIED: the call audio is long enough for the mux. If `call-audio.webm` is empty, mux without `--call`.
