# j1: Lost card in chat

> Status: not recorded yet. The spec and `narration.json` are ready. The supervisor chapter dry-runs against the fixture console; the customer chapters need the live stack and have not run against the current product. Times and the video link are filled in after the first accepted take.

A customer chats with the help page about a lost debit card. The assistant checks who they are, freezes the card after a read-back, and orders a replacement after a second read-back. A supervisor then checks the record. About 4 minutes (44 lines, about 170 s of narration), narrated, two seats: the customer's screen, then the supervisor's.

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
| 5 Supervisor view | Supervisor | Live wall filter Live, then Ended; the chat's row (Type Chat, tier strong_verified); Details: Verification strong_verified and Flow `main_line@v…`; Account actions: the freeze and the replacement rows, each read back, confirmed, done; Refused attempts: "No refused attempts on this call"; the Path (`handoff_lost_card`, `freeze_confirm`, `order_confirm`); a withheld turn in the transcript | D1, D2, D3, B1, B2, F2 |

The spec asserts each proof: the status texts, the withheld messages, "frozen", "on its way", the masked transcript (no customer ID or date of birth), the tier on the wall and the call page, the flow and version, and the six Account actions rows marked Done.

The chat runs on the page's default line (Main line). Its flow, `main_line`, routes to the same lost-card specialist as the Lost or stolen card line. The Call us panel shows "Main line" through the take and is never lit.

## What it does not show

- A freeze asked for before verification being refused. `j6` covers refusals.
- A phone call. That is `j2`.
- A person joining the chat (the label then reads "A person"). That is `j3`.
- Memory from an earlier chat (A12). The take runs within an hour of the erasure, when memory is fenced for the caller (`memory/app.py` FORGET_FENCE). It is planned for `j9`.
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
node scripts/demo_narrated_mux.mjs $DEMO_OUT/j1-lost-card-chat demos/j1-lost-card-chat/j1-lost-card-chat-demo.mp4 \
  --seat customer=$DEMO_OUT/j1-lost-card-chat/customer.webm --seat supervisor=$DEMO_OUT/j1-lost-card-chat/supervisor.webm
python3 scripts/check_demo_assets.py
```

From a git worktree, set `DEMO_CALLERS` and `DEMO_ROSTER` to the main checkout's files: they are not in a worktree.

Dry run offline (no stack, no writes): start the fixture console (`cd synapse/console/web && npm run dev:shots`), then from `e2e/` run the spec with `DEMO_FIXTURES=1 DEMO_CONSOLE=http://127.0.0.1:5174`. It runs chapter 5 only, on a fixture call, and never opens the customer page. The fixture call has refused attempts, so the "no refused attempts" line is skipped there.

## Timing notes

The assistant waits for a yes after each read-back (`timeout_s: 120` on the confirm steps). The spec types each yes during its line and presses Enter after the line ends. The assistant's wording varies between runs, so the spec matches read-backs by a question mark and outcomes only in messages after the yes. Nothing is trimmed; trims, if any, are listed here after the take.

## Chapters

Filled in after the take (first full frame of each chapter card).

| Time | Chapter |
|---|---|
| tbd | Ask for help |
| tbd | Prove who you are |
| tbd | Freeze the card |
| tbd | Order a replacement |
| tbd | Supervisor view |

## Unverified until the first take

Checked on the fixture console (chapter 5): the Live and Ended filters, the row click, the Details facts, the Account actions and Refused attempts panels, the Path card, the transcript, the end card, the captions at 22 px. Read from code only, not yet seen on the live page: the chat label "Automated assistant", the "Verification progress" checklist, the page at its own size with no zoom (the old take used 0.75), the six Account actions rows on a chat, an empty Refused attempts panel on a clean chat, and the `main_line` flow name in Details.
