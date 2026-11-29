# Dispute goes to a person

> Status: written 2026-11-28, not recorded yet. No live run. Plan id CX09 (function CU10, with AG6).

A customer asks to dispute a card charge in chat. No assistant tool opens a dispute, so the assistant hands the chat to a person, and a staff member takes it on the desk. About 1:30, narrated, two screens in turn, one chat.

## Seats

| Seat | Login | On camera |
|---|---|---|
| Customer | none (help page, line "Dispute a charge") | Chapter 1 |
| Desk | agent `demo-agent-1` | Chapter 2 |

One chat only. The desk page is open from the start and Away, so the chat queues. Its sync marker is taken after chapter 1, so the mux plays the customer first, then the desk taking that same chat. The customer page stays open off camera while the desk works. Its page is open from the start; its marker is taken late on purpose, and the mux cuts each seat's video before its marker (as `transfer-and-coach`'s first seat).

## Chapters (planned)

| Chapter | Proof on screen | Function ids |
|---|---|---|
| Title | Cold card "The assistant cannot open a dispute. A person takes it.", title card | |
| 1 Ask about a charge | The radio "Dispute a charge", the typed question, the assistant's line "I'll get a member of our team for you. It may take a minute or two.", the alert "Waiting for a person" with "A person will join this chat soon." | CU10 |
| 2 A person takes it | "Away: Break", Ready, a "Chat offer" with Why (a reason code) and Summary (a fixed sentence), Accept, the transcript with the question and "Sensitive values are hidden", a reply and Send, Hand back to AI, "How did it end: Resolved", Save wrap-up | DK1, DK2, AG6, DK3, DK6 |
| Close | End card "Try it" | |

Asserted off camera, never narrated: Trigger `caller_request`, the badge "not verified", "A colleague has joined the chat" and the reply on the customer page, the hand-back line, and that no assistant message says a dispute was opened.

## Caveats

- **The Summary is a fixed sentence.** It comes from `person_note` (`synapse/callstate/staff_escalation.py`), not from a model and not from the customer's words. Which of the three sentences shows depends on the reason the model picks: `asked_for_person`, `complaint` or `cannot_help`. The spec accepts any of the three, and the narration quotes none.
- **No queue place.** Call-state never sends `queue_position`, so the page shows "A person will join this chat soon.", never "You are number N in the queue."
- **No caller id is used.** `flows/dispute_line/v001.yaml` has only `check_verification`, with no verify tool. The plan named C2003, but nothing can verify on this line, so the offer reads "not verified" and C2003 is not consumed.

## Not shown

- A dispute being opened. `open_dispute` is a planned tool that call-state refuses for every caller (`synapse/studio/catalogue.py` PLANNED). No flow has it.
- A verified caller, the customer's view after the hand-back, a transfer, a voice call.
- Nobody free: with every agent Offline the assistant says "There's no one on the team free right now, so I'll keep helping you myself." instead (see `nobody-free-right-now`).

## Owner steps before each take

1. The stack runs with `ESCALATION_HUMANS=1` (`deploy/compose.demo.yaml`).
2. Sign `demo-agent-1` out of the console everywhere else. No other agent signed in or Ready on any team.
3. Queue `general` open (seeded `always`), ring time 20 s or more. The spec refuses if the offer beats do not fit the ring (`DEMO_RING_S` if you raised it).
4. No live call on the stack and nobody waiting.
5. The line "Dispute a charge" bound to `dispute_line` (`flows/entrypoints.json`).
6. Clips made (see Reproduce). No reseed.

## Before recording (UNVERIFIED)

1. UNVERIFIED: the dispute line's front door calls `request_human` on its own after one question. No spec or recording has run this line (`demo_run_guide_caller-customer-voice.md` CU10). If the model asks a question back first, the spec fails rather than nudge on camera.
2. UNVERIFIED: the chat shows the fixed line "I'll get a member of our team for you..." as an assistant bubble (`speak_answer` says it; no recorded take asserted it in chat).
3. UNVERIFIED: the radio label starts with "Dispute a charge" at 1280x720 with the page zoomed to 0.75 (`everyday-requests.spec.mjs` uses the same radio pattern; that take failed on another check).
4. UNVERIFIED: the live `dispute_line` version. The repo's `entrypoints.json` says v001; the live `flows/` may differ.
5. UNVERIFIED: the narration fits the 20 s ring with real clip lengths. The spec checks it from `durations.json` before any contact.

## Demo data

Synapse Bank, its customers and its staff are fictional. A "Demo data" tag is on screen for the whole video. No customer ID, PIN, code or card number is typed, shown or spoken.

## What a take changes

| Change | Lasts | Reset |
|---|---|---|
| One customer chat with model replies | Call records | None. Book the model calls in the demo spend ledger |
| One escalation and one wrap-up by `demo-agent-1` | For good | None needed |
| Presence of `demo-agent-1` | Until changed | The spec ends it Offline and asserts it, also after a failure |

Escalations count against the per-peer cap (60 per hour, shared by every demo caller).

## Reproduce

From a worktree, point `DEMO_ROSTER` at the main repo's `secrets/demo-roster.md`.

```sh
export DEMO_OUT=$HOME/synapse-run/demo-out
scripts/demo_narration.sh dispute-goes-to-a-person
cd e2e && DEMO_CONFIRM=1 DEMO_ROSTER=$PWD/../secrets/demo-roster.md \
  perl -e 'alarm 900; exec @ARGV' npx playwright test -c demo/playwright.config.mjs --headed demo/dispute-goes-to-a-person.spec.mjs
cd .. && node scripts/check_demo_gaps.mjs $DEMO_OUT/dispute-goes-to-a-person
node scripts/demo_narrated_mux.mjs $DEMO_OUT/dispute-goes-to-a-person demos/dispute-goes-to-a-person/dispute-goes-to-a-person-demo.mp4 \
  --seat customer=$DEMO_OUT/dispute-goes-to-a-person/customer.webm --seat agent=$DEMO_OUT/dispute-goes-to-a-person/agent.webm
python3 scripts/check_demo_assets.py
```

There is no fixture dry run: the spec opens the live caller page. To do it by hand, see [GUIDE.md](GUIDE.md).

## Takes

| Run | Result |
|---|---|
| none | Not recorded yet |

## Source

Built from `a-person-takes-over` (its desk beats and live-proven selectors), cut to one chat. Facts from `flows/dispute_line/v001.yaml`, `synapse/workers/human.py`, `synapse/escalation/machine.py` and `synapse/callstate/staff_escalation.py`.
