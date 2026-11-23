# j1: Lost card in chat

A customer chats with the help page about a lost debit card. The assistant checks who they are, freezes the card after a read-back, and orders a replacement after a second read-back. A supervisor then checks the record. About 3 minutes, narrated, two screens (the customer's, then the supervisor's).

[Watch the video](j1-lost-card-chat-demo.mp4) (`j1-lost-card-chat-demo.mp4`).

## Who it is for

- Anyone who wants one complete outcome: a customer helped with no staff, and a record of it.
- Buyers and risk reviewers: the identity check, the read-back before each change, and the withheld values.

## What it shows

| Chapter | Seat | Proof on screen |
|---|---|---|
| Ask for help | Customer | The chat opens with "I lost my debit card." |
| Prove who you are | Customer | Private fields show dots. The chat shows only "customer ID withheld" and "date of birth withheld". The status changes from "Not yet verified" to "We have confirmed it is you" |
| Freeze the card | Customer | The assistant reads the freeze back by itself once the customer is verified, waits for yes, then says the card is frozen |
| Order a replacement | Customer | Same read-back, then "a replacement is on its way" |
| Supervisor view | Supervisor | Live wall filtered to Ended, the call page (path, transcript with withheld values), and Account actions with each row "Done" |

## What it does not show

- A freeze asked for before verification being refused. No take records it.
- A phone call. That is a later demo (`j2`).
- The console audit log entry for the freeze. That log lists staff actions; the freeze is shown in Account actions.
- A real bank. The bank behind the demo is a sample service, and it has no unfreeze.

## Chapters

From `chapters.txt` of the recording. The video opens with the outcome and a title card (0:00 to 0:23).

| Time | Chapter |
|---|---|
| 0:23 | Ask for help |
| 0:33 | Prove who you are |
| 1:19 | Freeze the card |
| 1:39 | Order a replacement |
| 2:09 | Supervisor view |

## Demo data

Synapse Bank, the customer ("Cy Demo") and the account are fictional. The ID, date of birth and one-time code are demo values. They go into private fields (dots on screen). The one-time code on the Demo phone panel is blurred in the video. The call id, its short form and the trace ids on the supervisor screen are blurred from the first frame they enter the page.

## Timing notes

The assistant waits about 20 seconds for a yes after a read-back, then drops the request ("Okay, I haven't frozen anything"). The spec sends each yes within about 13 seconds of the read-back, so keep the narration around that step short.

## Trims

Silent waits for the assistant are not trimmed. The video holds the chat while the assistant answers.

## Narration

Narration is AI-generated with Orpheus-3B (Canopy Labs, Apache 2.0, built on Llama 3.2). Lines are in [narration.json](narration.json).

## Reproduce

Needs the live stack and the demo build of the customer page (`STACK_DEMO=1`, which adds the Demo phone panel). The run changes live state: the card ends up frozen and a replacement is ordered. Reseed first, then make the clips, then record from `e2e/`.

```sh
export DEMO_OUT=$HOME/synapse-run/demo-out
DEMO_RESEED_CONFIRM=1 BACKUP_DIR=$DEMO_OUT scripts/demo_reseed.sh   # see ../reseed-demo-callers.md
scripts/demo_narration.sh j1-lost-card-chat
cd e2e && DEMO_CONFIRM=1 perl -e 'alarm 900; exec @ARGV' npx playwright test -c demo/playwright.config.mjs --headed demo/j1-lost-card-chat.spec.mjs
cd .. && node scripts/check_demo_gaps.mjs $DEMO_OUT/j1-lost-card-chat   # fails if any quiet between lines is under 0.5 s
node scripts/demo_narrated_mux.mjs $DEMO_OUT/j1-lost-card-chat demos/j1-lost-card-chat/j1-lost-card-chat-demo.mp4 \
  --seat customer=$DEMO_OUT/j1-lost-card-chat/customer.webm --seat supervisor=$DEMO_OUT/j1-lost-card-chat/supervisor.webm
```

The spec asserts each proof moment: the status text, the withheld messages, "frozen", "on its way", masked transcript, and the Account actions rows for the request, confirm, freeze and order, all "Done". It reads the persona from the seeded callers file and prints no secret.
