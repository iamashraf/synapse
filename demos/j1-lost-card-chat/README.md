# j1: Lost card in chat

A customer chats with the help page about a lost debit card. The assistant checks who they are, freezes the card after a read-back, and orders a replacement after a second read-back. A supervisor then checks the record. About 3 minutes 20 (3:23), narrated, two screens (the customer's, then the supervisor's).

[Watch the video](j1-lost-card-chat-demo.mp4) (`j1-lost-card-chat-demo.mp4`).

## Who it is for

- Anyone who wants one complete outcome: a customer helped with no staff, and a record of it.
- Buyers and risk reviewers: the identity check, the read-back before each change, and the withheld values.

## What it shows

| Chapter | Seat | Proof on screen |
|---|---|---|
| Ask for help | Customer | The chat opens with "I lost my debit card." |
| Prove who you are | Customer | Private fields show dots. The chat shows only "customer ID withheld" and "date of birth withheld". The status changes from "Not yet verified" to "We have confirmed it is you" |
| Freeze the card | Customer | The assistant hands the chat to its lost-card specialist, reads the freeze back, waits for yes (sent only after the voice line), then says the card is frozen |
| Order a replacement | Customer | Same read-back, then "a replacement is on its way" |
| Supervisor view | Supervisor | Live wall filtered to Ended (the row shows Type "Chat" and the verified tier), the call page (Verification: strong_verified, the Path card with the step names explained, transcript with withheld values), and Account actions with each row "Done" |

## What it does not show

- A freeze asked for before verification being refused. No take records it. The video says a later demo covers it (`j6`, planned and not recorded yet).
- A phone call. That is a later demo (`j2`).
- The console audit log entry for the freeze. That log lists staff actions. The record shown here is the call page (Account actions), not the audit log.
- A real bank. The bank behind the demo is a sample service, and it has no unfreeze.

## Chapters

Times are the first full frame of each chapter card in the final video (found by scanning the 5 fps frames, rounded up to the next whole second), not the values in `chapters.txt`. The opening (cold open, title, the risk, the status) runs from 0:00 to 0:31, and ends on the chapter 1 card.

| Time | Chapter |
|---|---|
| 0:31 | Ask for help |
| 0:43 | Prove who you are |
| 1:31 | Freeze the card |
| 1:54 | Order a replacement |
| 2:21 | Supervisor view |

## Demo data

Synapse Bank, the customer ("Cy Demo") and the account are fictional. A "Demo data" tag is on screen for the whole video (bottom-left corner). The ID, date of birth and one-time code are demo values. They go into private fields (dots on screen). The one-time code on the Demo phone panel is blurred in the video. The call id, its short form and the trace ids on the supervisor screen are cut to dots plus their last 4 characters from the first frame they enter the page. The product's own masking is untouched: the chat shows "[customer ID withheld]" and the narration points at the withheld code length and the withheld card number in the chat.

## Timing notes

The assistant waits about 20 seconds for a yes after a read-back, then drops the request ("Okay, I haven't frozen anything"). The spec types each yes during its voice line and presses Enter after the line ends, about 9 seconds after the read-back, so keep the narration around that step short. The assistant's wording varies between runs, so the spec matches read-backs by a question mark and outcomes only in messages after the yes.

## Trims

Nothing is trimmed. The assistant's replies to each yes (freeze, order) arrive within about 3 s, so no line covers them: the reply is not on screen until its own line starts. Two stretches over 3 s have no narration: 3.8 s after the topic click (the chapter 2 card and the message "I lost my debit card." held on screen), and 3.2 s while the customer's order request is typed.

## Narration

Narration is AI-generated with Orpheus-3B (Canopy Labs, Apache 2.0, built on Llama 3.2). Lines are in [narration.json](narration.json).

## Reproduce

Needs the live stack and the demo build of the customer page (`STACK_DEMO=1`, which adds the Demo phone panel). The run changes live state: the card ends up frozen and a replacement is ordered. Reseed first, then make the clips, then record from `e2e/`.

```sh
export DEMO_OUT=$HOME/synapse-run/demo-out
DEMO_RESEED_CONFIRM=1 BACKUP_DIR=$DEMO_OUT scripts/demo_reseed.sh   # see ../reseed-demo-callers.md
scripts/demo_narration.sh j1-lost-card-chat
cd e2e && DEMO_CONFIRM=1 perl -e 'alarm 900; exec @ARGV' npx playwright test -c demo/playwright.config.mjs --headed demo/j1-lost-card-chat.spec.mjs
cd .. && node scripts/check_demo_gaps.mjs $DEMO_OUT/j1-lost-card-chat   # fails if any quiet is under 0.5 s (1.0 s in the cold open); lists silences over 3 s
node scripts/demo_narrated_mux.mjs $DEMO_OUT/j1-lost-card-chat demos/j1-lost-card-chat/j1-lost-card-chat-demo.mp4 \
  --seat customer=$DEMO_OUT/j1-lost-card-chat/customer.webm --seat supervisor=$DEMO_OUT/j1-lost-card-chat/supervisor.webm
```

The spec asserts each proof moment: the status text, the withheld messages, "frozen", "on its way", masked transcript, and the Account actions rows for the request, confirm, freeze and order, all "Done". It reads the persona from the seeded callers file and prints no secret.
