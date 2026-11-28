# A person takes over

> Status: not recorded. The spec and `narration.json` are ready; no live take or rehearsal has run. Times are tbd.

A customer asks for a person in chat and sees the handover from their side: the queue place, a colleague joining, the reply, the hand-back. Then the staff member's desk takes the next customer who asks: Ready, the offer with its summary, Accept, a reply, Hand back to AI, the wrap-up. About 2.5 minutes (24 lines), narrated, two screens in turn.

## Seats

| Seat | Login | On camera |
|---|---|---|
| Customer | none (help page) | Chapter 1 |
| Desk | agent `demo-agent-1` | Chapter 2 |

The two chapters show two contacts. The mux plays each seat once, in turn, so the desk part cannot replay the customer's chat. The narration says "the next customer". In chapter 1 the same agent takes the chat on an offscreen desk.

## Chapters

| Time | Chapter | Proof on screen | Function ids |
|---|---|---|---|
| tbd | Title | Title card | |
| tbd | 1 Ask for a person | "Talk to a person", the alert "Waiting for a person" with "You are number N in the queue.", "A colleague has joined the chat", the reply marked "A person", "The person has left. The assistant is helping you again.", End chat | CU7 |
| tbd | 2 Take the chat | "You are offline", Ready, a Chat offer with Summary "The caller asked for a person." and the badge "not verified", Accept, the transcript ("Sensitive values are hidden"), a reply and Send, "Sent.", Hand back to AI, "How did it end: Resolved", Save wrap-up, "No one is waiting for you" | DK1, DK2, AG6, DK3, DK6 |
| tbd | Close | End card "Try it" | |

The spec asserts every narrated claim: the strict queue-place text, the joined line, "A person" on the reply, the left line, the summary, trigger `caller_request` and badge, "Sent.", Ready after the wrap-up. Off camera it also asserts that the second customer got the reply and the hand-back line.

## Not shown

- Away with a reason, a declined or missed offer, a voice call, a transfer: see `transfer-and-coach` for the transfer.
- A verified caller on the offer: the "Talk to a person" line has no bank tools, so every offer reads "not verified".
- My calls (DK7).

## Owner steps before each take

1. The stack runs with human handoff on: `ESCALATION_HUMANS=1` (`deploy/compose.demo.yaml`).
2. Sign `demo-agent-1` out of the console everywhere else. The spec signs it in twice, one context after the other.
3. No other agent Ready on any team. The first chat must queue so the customer sees a queue place. The spec sets `demo-agent-1` Away for that.
4. Queue `general` open, ring time 20 s or more (seeded default 20 s). The spec refuses if the offer beats do not fit the ring (`DEMO_RING_S` if you raised it).
5. No live call on the stack and nobody waiting.
6. Clips made (see Reproduce). No reseed: nobody is verified.

## Demo data

Synapse Bank, its customers and its staff are fictional. A "Demo data" tag is on screen for the whole video. No customer ID, PIN, code or card number is typed, shown or spoken.

## What a take changes

| Change | Lasts | Reset |
|---|---|---|
| Two customer chats with model replies | Call records | None. Book the model calls in the demo spend ledger |
| Two wrap-ups by `demo-agent-1` | For good | None needed |
| Presence of `demo-agent-1` | Until changed | The spec ends it Offline and asserts it, also after a failure |

## Reproduce

From a worktree, point `DEMO_ROSTER` at the main repo's `secrets/demo-roster.md`.

```sh
export DEMO_OUT=$HOME/synapse-run/demo-out
scripts/demo_narration.sh a-person-takes-over
cd e2e && DEMO_CONFIRM=1 DEMO_ROSTER=$PWD/../secrets/demo-roster.md \
  perl -e 'alarm 900; exec @ARGV' npx playwright test -c demo/playwright.config.mjs --headed demo/a-person-takes-over.spec.mjs
cd .. && node scripts/check_demo_gaps.mjs $DEMO_OUT/a-person-takes-over
node scripts/demo_narrated_mux.mjs $DEMO_OUT/a-person-takes-over demos/a-person-takes-over/a-person-takes-over-demo.mp4 \
  --seat customer=$DEMO_OUT/a-person-takes-over/customer.webm --seat agent=$DEMO_OUT/a-person-takes-over/agent.webm
python3 scripts/check_demo_assets.py
```

There is no fixture dry run: the spec opens the live caller page. To do it by hand, see [GUIDE.md](GUIDE.md).

## Unverified until a live run

- The customer page selectors were run live in j4 (queue status, joined line, reply), the `.who` label and the strict queue-place text were not.
- The exact joined text "A colleague has joined the chat" comes from the old j3 spec, which only ran against fixtures.
- Real clip lengths, so the ring check and the 2.5 minute estimate.

## Source

Built from the old j3 package (`git show 85d2e387:demos/j3-person-takes-over/README.md`, its spec and narration) cut to this one function, with j4's live-proven chat selectors.
