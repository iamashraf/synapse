# j1: Lost card in chat

> Status: take 1 recorded 2026-11-28 on the live demo stack (app image 64891d79e0b8, main 20cfea39), reviewed frame by frame at every cue (+1.5 s and +3.5 s). Video: [j1-lost-card-chat-demo.mp4](j1-lost-card-chat-demo.mp4), 4 min 3 s, 3.4 MB (3,512,558 bytes). **Not accepted:** two flaws on screen (see [Take notes](#take-notes)). A second take needs the owner's reset first. Narration is AI-generated and nobody has listened to it yet.

A customer chats with the help page about a lost debit card. The assistant checks who they are, freezes the card after a read-back, and orders a replacement after a second read-back. A supervisor then checks the record. 4 min 3 s (45 lines, 478 words, about 160 s of narration), narrated, two seats: the customer's screen, then the supervisor's.

This replaces the approved take of 2026-11-24 (deleted in `1466763a`). The script is the same; it is rebuilt for the current product.

## Who it is for

- Anyone who wants one complete outcome: a customer helped with no staff, and a record of it.
- Buyers and risk reviewers: the identity check, the read-back before each change, the withheld values.

## What it shows

| Chapter | Seat | Proof on screen | demo.md features |
|---|---|---|---|
| Open | Customer | Status "Not yet verified" | |
| 1 Ask for help | Customer | Topic "Lost or stolen card" sends "I lost my debit card." The chat's label reads "Automated assistant" | A1 |
| 2 Prove who you are | Customer | The "Verification progress" checklist (Customer ID, Date of birth, One-time code). Private fields show dots. The chat shows "[customer ID withheld]", "[date of birth withheld]" and the code length as withheld. The Demo phone panel (code blurred). The status changes to "We have confirmed it is you" | A2, F2 |
| 3 Freeze the card | Customer | The hand-off message, the read-back with "ending [number withheld]", the yes, then "frozen" | A3, B1 |
| 4 Order a replacement | Customer | The second read-back, the yes, "a replacement is on its way", End chat | A3 |
| 5 Supervisor view | Supervisor | Live wall filter Live, then Ended; the chat's row (Type Chat, tier strong_verified); Details: Verification strong_verified and Flow `main_line@v…`; Account actions: the freeze and the replacement rows, each read back, confirmed, done; Refused attempts: the hand-off, refused before verification; the Path (`handoff_lost_card`, `freeze_confirm`, `order_confirm`); a withheld turn in the transcript | D1, D2, D3, B1, B2, F2 |

The spec asserts each proof: the status texts, the withheld messages, "frozen", "on its way", the masked transcript (no customer ID or date of birth), the tier on the wall and the call page, the flow and version, and the six Account actions rows marked Done.

The chat runs on the page's default line (Main line). Its flow, `main_line`, routes to the same lost-card specialist as the Lost or stolen card line. The Call us panel shows "Main line" through the take and is never lit.

## What it does not show

- A freeze asked for before verification being refused. `j6` covers refusals. The one refusal shown is the front door's own hand-off, which call-state refuses until the customer is verified (below).
- A phone call. That is `j2`.
- A person joining the chat (the label then reads "A person"). That is `j3`.
- Memory from an earlier chat (A12). Cy Demo had no earlier chat with a verified customer id since the erasure, so there is nothing to recall. It is planned for `j9`.
- The call summary a specialist hand-off writes. It is shown to staff on a desk offer (`j3`), not on the call page.
- The console audit log entry. The record shown is the call page.
- A real bank. The bank behind the demo is a sample service, and it has no unfreeze.

## Narration

AI-generated with Orpheus-3B (Canopy Labs, Apache 2.0, built on Llama 3.2). Lines are in [narration.json](narration.json), each 20 words or fewer. Every chapter line lights the thing it names (`n.show` or `n.point`). Bare lines are the cold open, the title, the risk, the scope, the close and one wait line while the assistant writes.

## Demo data

Synapse Bank, the customer (Cy Demo) and the account are fictional. A "Demo data" tag is on screen for the whole video. The ID, date of birth and one-time code are read at run time from the seeded callers file and typed into private fields (dots). The one-time code on the Demo phone panel is blurred from the first frame it enters the page. Call ids and trace ids on the supervisor page are cut to dots plus their last 4 characters. The product's own masking is untouched.

## Prerequisites

- The live demo stack with the demo build of the customer page (`STACK_DEMO=1`, which adds the Demo phone panel) and `SYNAPSE_CHAT_VERIFY=1`.
- The Main line on a `main_line` version with `freeze_confirm` and `order_confirm` steps (v005 on the live stack, uncommitted in `flows/entrypoints.json`).
- The roster user `demo-sup-1` (supervisor) in `secrets/demo-roster.md`, or `DEMO_ROSTER` pointing at it.
- Narration clips made first: `scripts/demo_narration.sh j1-lost-card-chat`.
- Nobody else starting a chat or call while the wall is open: the spec reads the newest ended row.

## Reset before each take

The card ends up frozen and a replacement ordered, and the bank has no unfreeze. Before every take, in this order:

1. The owner erases C2001 to C2003 on `/admin/privacy` (a superuser login; each erasure must end `done`). This takes Cy Demo's memory away and is required for `j2` (C2001).
2. `DEMO_RESEED_CONFIRM=1 scripts/demo_reseed.sh` from the main checkout. See [../reseed-demo-callers.md](../reseed-demo-callers.md).

j1 uses Cy Demo and j2 uses Ana Demo, so both takes run on one reset. Never paste credentials or one-time codes anywhere: they live in `.secrets/demo/seed-callers.env` and `secrets/demo-roster.md`.

## Reproduce

```sh
export DEMO_OUT=$HOME/synapse-run/demo-out
scripts/demo_narration.sh j1-lost-card-chat
cd e2e && DEMO_CONFIRM=1 perl -e 'alarm 900; exec @ARGV' npx playwright test -c demo/playwright.config.mjs --headed demo/j1-lost-card-chat.spec.mjs
cd .. && node scripts/check_demo_gaps.mjs $DEMO_OUT/j1-lost-card-chat
node scripts/demo_narrated_mux.mjs $DEMO_OUT/j1-lost-card-chat $DEMO_OUT/take.mp4 \
  --seat customer=$DEMO_OUT/j1-lost-card-chat/customer.webm --seat supervisor=$DEMO_OUT/j1-lost-card-chat/supervisor.webm
# cut the silent end card 2 s after the last line ends (take 1: 243.2 s)
ffmpeg -i $DEMO_OUT/take.mp4 -t 243.2 -c copy -movflags +faststart demos/j1-lost-card-chat/j1-lost-card-chat-demo.mp4
python3 scripts/check_demo_assets.py
```

From a git worktree, set `DEMO_CALLERS` and `DEMO_ROSTER` to the main checkout's files: they are not in a worktree.

Dry run offline (no stack, no writes): start the fixture console (`cd synapse/console/web && npm run dev:shots`), then from `e2e/` run the spec with `DEMO_FIXTURES=1 DEMO_CONSOLE=http://127.0.0.1:5174`. It runs chapter 5 only, on a fixture call, and never opens the customer page. The fixture call has refused attempts, so the "no refused attempts" line is skipped there.

## Timing notes

The assistant waits for a yes after each read-back (`timeout_s: 120` on the confirm steps). The spec types each yes during its line and presses Enter after the line ends. The assistant's wording varies between runs, so the spec matches read-backs by a question mark and outcomes only in messages after the yes. Nothing is trimmed.

## Chapters

First frame of each chapter card in take 1.

| Time | Chapter |
|---|---|
| 0:30 | Ask for help |
| 0:49 | Prove who you are |
| 1:45 | Freeze the card |
| 2:08 | Order a replacement |
| 2:34 | Supervisor view |

## Take notes

One live take, after preparation that froze nothing. Every check in the spec passed, soft ones included.

| Run | What | Result |
|---|---|---|
| Throwaway chat | Topic "Lost or stolen card", stopped at the Customer ID prompt, ended | Selectors of chapter 1 and the private field. Found the refused hand-off (below) |
| Rehearsals 1 and 2 | The spec cut before the code: Cy Demo's ID and date of birth typed, the code shown and blurred but never typed, then End chat. Chapter 5 on the live wall row, then on an old j1 chat for the actions and path | No customer id reaches the call before the code, so no memory was written. Fixed: the label light was left behind when the Customer ID field scrolled the page; Account actions now scrolls with its title |
| Take 1 | The full spec, Cy Demo | Passed. Not accepted for the two flaws below |

Take 1 flaws, each fixed in the spec for take 2:

- 1:48 to 1:50, the hand-off line: the read-back arrived during the line and scrolled the chat log, so the light stayed where the hand-off message had been and sat on the read-back's lower half. The spec now waits for the read-back before lighting the hand-off.
- 3:51 to 3:57, the `limits` line: the recording kept the transcript page with its old caption for about 6 s (the raw `supervisor.webm` too) and showed the end card only at the next caption change, with the last line. The cause is not known. `card()` in `e2e/demo/cards.mjs` now waits for two animation frames (at most 1 s) and makes an invisible change 300 ms later, so the recorder gets a fresh frame. A probe run showed the card on time; the stall did not happen in the rehearsals either, so this is not proven.

- 2:13, after `order-ask`: 3.2 s with no narration while the request was still being typed (the gap check's limit is 3 s). The request is now "I'd also like a replacement card." with a shorter hold; a probe on a throwaway chat had no quiet over 3 s.
- 2:32, the customer part ends on the End chat confirm strip: the mux ends a seat at its last changed frame, and "Chat ended" was below the fold. The spec scrolls it into view inside the line and clears the caption 2.5 s later; the probe shows "Chat ended" for about 5 s.

Untested until take 2: the hand-off reorder and its wait line need a verified caller. Smaller notes: the reply "Done. ... is now frozen." shows about 1 s before its own line; `done-2`, `masked-card` and `title` are spoken fast (4.3 to 5.0 words a second); re-roll them before take 2 if wanted, since clip lengths set the pacing. The MP4 is cut 2 s after the last line (the video ran 3.8 s past the audio).

Found on the live product:

- Every lost-card chat logs one refused attempt, "Hand-off to a specialist". Repro: on the help page choose "Lost or stolen card"; about 3 s later the call-state log reads "handoff refused: tier too low: needs strong_verified" and the call page's Refused attempts lists it. The front door asks for the hand-off before verifying. The take narrates it (`sup-refused`); `sup-refusals` stays for a clean chat.
- Live wall, filter Ended with no rows: the empty state reads "No live calls. Calls appear here as they start."

Left on the stack: Cy Demo's card frozen, a replacement ordered and a memory record of the chat (call `c967`, verified, so its summary was saved); three unverified chats: `0bf0` (the throwaway), `755c` and `b504` (the rehearsals; each issued one code that was never used). Spend: about $0.0022 of model calls (take $0.0011).
