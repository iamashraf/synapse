# j2: Lost card by phone

> Status: re-record pending. The video and this page describe the earlier keypad take. The spec and `narration.json` are already the voice-auth version: the caller says the real customer ID in the enrolled synthetic voice, the voice match replaces the keypad, and the spoken ID and the card digits are muted in the published audio.

A customer phones the help page about a lost debit card. The assistant tries to know them by voice, falls back to a keypad for the PIN, freezes the card after a read-back, and a supervisor checks the record. About 5 minutes (5:03), narrated, two screens (the customer's, then the supervisor's). It is the same story as the previous demo (Lost card in chat), on a voice call.

[Watch the video](j2-lost-card-call-demo.mp4) (`j2-lost-card-call-demo.mp4`).

## Who it is for

- Buyers and operations leads: a voice call that ends with a changed account and a record of it.
- Risk reviewers: the PIN goes on a keypad and never through the assistant, the card is frozen only after a read-back and a yes.

## What it shows

| Chapter | Seat | Proof on screen and in the audio |
|---|---|---|
| Start the call | Customer | The customer picks the line "Lost or stolen card" and presses Call us. The page says "On a call" and the assistant's greeting is heard |
| Prove who you are | Customer | The assistant asks for the customer ID by voice. The customer says a made-up number three times, so the voice check fails. The assistant opens a keypad (the page says the keys go straight to the bank). Private fields show dots. The status changes from "Not yet verified" to "We have confirmed it is you" |
| Freeze the card | Customer | The customer asks for the freeze, the assistant reads it back and asks, the customer says yes, the assistant says the card is frozen (all heard, not on screen) |
| Supervisor view | Supervisor | Live wall filtered to Ended (Type "Call", verified tier), the call page (Verification: strong_verified, the Path card, the transcript with both sides and the card number withheld) and Account actions: "Freeze read back", "Caller confirmed the freeze" and "Card frozen", each "Done" |

## What it does not show

- A freeze asked for before verification being refused. The video says a later demo covers it.
- Ordering a replacement card by phone. The previous demo (Lost card in chat) shows the order. This one stops after the freeze to stay short.
- The LLM cost of the call. The cost panel was empty when the supervisor opened the page right after the call ended ("Cost is written when the call ends"), so it is not shown.
- The console audit log entry for the freeze. The record shown is the call page (Account actions), not the audit log.
- A real bank. The bank behind the demo is a sample service, and it has no unfreeze.
- A caller whose voice is recognised. This take gives a made-up number, so the voice check fails and falls back to the keypad.

## Chapters

Times are the first full frame of each chapter card in the final video (found by scanning the 5 fps frames, rounded up to the next whole second), not the values in `chapters.txt`. The opening (cold open, title, the risk, the status) runs from 0:00 to 0:30, and ends on the chapter 1 card.

| Time | Chapter |
|---|---|
| 0:31 | Start the call |
| 0:51 | Prove who you are |
| 3:11 | Freeze the card |
| 4:01 | Supervisor view |

## Voices

- Narrator: Orpheus-3B (Canopy Labs, Apache 2.0, built on Llama 3.2), AI-generated. Lines are in [narration.json](narration.json).
- Customer: a synthetic voice (Kokoro `am_michael`) played into the call as the microphone. The lines are in `scripts/demo_caller_wavs.sh`.
- Assistant: the product's own text-to-speech.
- The narrator speaks only while the call is quiet. The spec waits until the assistant has been silent for 1.5 s before every line and waits out the assistant's one reminder prompt ("Are you still there?"). Checked on the raw call recording: no narrator line overlaps any call audio, and the narrator starts at its cue with silence before it.

## Demo data

Synapse Bank, the customer ("Ana Demo") and the account are fictional. A "Demo data" tag is on screen for the whole video (bottom-left corner). The customer ID, last 4 digits of the card and PIN are demo values. They are typed into private fields (dots on screen) and are never spoken: the number the customer says to the voice check is made up (C, 9, 9, 9, 9) and matches nobody. The call id, its short form and the trace ids on the supervisor screen are cut to dots plus their last 4 characters from the first frame they enter the page. The product's own masking is untouched: the transcript shows "[number withheld]" for the card number. The call panel lists the browser's virtual test devices; the video relabels them "Test microphone" and "Test speaker" (the page text is edited, the audio is real).

## Timing notes

Nothing is trimmed. The assistant takes 3 to 11 s to answer after the customer speaks and the call page shows nothing meanwhile, so each of those waits is a stretch with no narration (a short line covers the first seconds of the longest ones). The longest are about 10 s after the freeze request and about 6 s after "Done". About 14 s of typing (Customer ID, last 4 digits, PIN) have no narration while it is visibly in progress. The keypad opens with the assistant's message and a reminder follows 4 to 7 s later, so about 6 s after that message have no narration. The assistant's replies are louder than the customer and the narrator; the levels were left as recorded.

## Reproduce

Needs the live stack and the demo build of the customer page. The run changes live state: the card ends up frozen. Reseed first, then make the narrator clips and the customer WAVs, then record from `e2e/` (about 5 minutes of real time). The take spends model calls (one voice call, about 7 model requests).

```sh
export DEMO_OUT=$HOME/synapse-run/demo-out
DEMO_RESEED_CONFIRM=1 BACKUP_DIR=$DEMO_OUT scripts/demo_reseed.sh   # see ../reseed-demo-callers.md
scripts/demo_narration.sh j2-lost-card-call
PKI_DIR=$PWD/.pki/live/agent-client scripts/demo_caller_wavs.sh $DEMO_OUT/wav-j2   # then delete id.wav: this demo never speaks the ID
cd e2e && DEMO_CONFIRM=1 perl -e 'alarm 1200; exec @ARGV' npx playwright test -c demo/playwright.config.mjs --headed demo/j2-lost-card-call.spec.mjs
cd .. && node scripts/check_demo_gaps.mjs $DEMO_OUT/j2-lost-card-call
node scripts/demo_narrated_mux.mjs $DEMO_OUT/j2-lost-card-call demos/j2-lost-card-call/j2-lost-card-call-demo.mp4 \
  --seat caller=$DEMO_OUT/j2-lost-card-call/caller.webm,$DEMO_OUT/j2-lost-card-call/call-audio.webm --seat supervisor=$DEMO_OUT/j2-lost-card-call/supervisor.webm
```

The spec asserts each proof moment: the customer page shows "We have confirmed it is you", the assistant asks for the ID by voice and then points to the keypad, the read-back of the freeze comes before the customer's answer and the "frozen" reply (checked by speaker and position in the live transcript, not by the customer's words), the call page shows Verification strong_verified, the transcript hides the customer ID and PIN, and Account actions lists the request, confirm and freeze rows as "Done". It reads the persona from the seeded callers file and prints no secret.
