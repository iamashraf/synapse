# Decline an offer

> Status: not recorded. The spec and `narration.json` are ready; nothing has run against the live stack.

One agent declines a chat offer and stays Ready. The same chat is then offered to the next agent who goes Ready. That agent lets the offer run out, and the desk sets them Away with "You missed an offer." About 1 minute, 15 lines, two desks in turn.

## Seats

| Seat | Login | On camera |
|---|---|---|
| agent | `demo-agent-1` | Chapter 1: Away, Ready, the offer, Decline, still Ready |
| second | `demo-agent-2` | Chapter 2: Offline, Ready, the same chat offered, the ring runs out, the missed-offer alert, Away |
| customer | none (help page) | Off camera: one chat that presses "Talk to a person" |

The mux plays the two desks one after the other. Both pages stay open the whole take: agent one's page is still Ready while chapter 2 runs.

## Chapters

| Time | Chapter | Proof on screen | Function ids |
|---|---|---|---|
| tbd | Open | Title card | |
| tbd | 1 Decline | Card "A customer is waiting for a person", Away pressed, Ready, a Chat offer with Summary "The caller asked for a person." and "Offer ends in", Decline, "No one is waiting for you", Ready still pressed | DK1, DK2 |
| tbd | 2 The next agent | "You are offline", Ready, a Chat offer, "Offer ends in", the alert "You are Not ready" with "You missed an offer. Set Ready to take calls again.", Away pressed | DK1, DK2 |
| tbd | Close | End card | |

The spec asserts every narrated claim: the chat queued before chapter 1 (queue API), the summary, the offer gone and Ready after Decline, the chat back in the queue, the same call id waiting and offered in chapter 2 (queue API, off camera), no second offer to agent one, the alert text and Away pressed.

How it works in code (`escalation/machine.py`): Decline moves the chat back to queued, keeps the agent Ready and adds them to `declined_by`. A ring that runs out (20 s on General) sets the agent `not_ready` with reason `missed_offer` and adds them too. Neither agent is offered this chat again.

## What it does not show

- Accept, reply or wrap-up: see `a-person-takes-over`.
- Which of two Ready agents the router picks first: the spec makes only one agent Ready per offer.
- What the customer sees while the chat waits, or what happens at the 180 s max wait.
- The Away reason on a supervisor screen.

## Owner steps before each take

1. The stack runs with human handoff on: `ESCALATION_HUMANS=1` (`deploy/compose.demo.yaml`).
2. Sign `demo-agent-1` and `demo-agent-2` out of the console everywhere else.
3. No agent Ready, no live call, nobody waiting. The spec checks this and refuses.
4. Queue `general` open, ring time 20 s, max wait 180 s (seeded defaults). The spec refuses if the offer beat does not fit the ring (`DEMO_RING_S` if you changed it).
5. Clips made (see Reproduce). No reseed: nobody is verified.

## What a take changes

| Change | Lasts | Reset |
|---|---|---|
| One customer chat with model replies | Call record | None. Book the model calls in the demo spend ledger |
| One decline and one missed offer, audited | For good | None |
| Presence of both agents | Until changed | The spec ends both Offline and asserts it, also after a failure |

## Takes

| Run | Result |
|---|---|
| not recorded yet | |

## Reproduce

From a worktree, point `DEMO_ROSTER` at the main repo's `secrets/demo-roster.md`.

```sh
export DEMO_OUT=$HOME/synapse-run/demo-out D=$HOME/synapse-run/demo-out/decline-an-offer
scripts/demo_narration.sh decline-an-offer
cd e2e && DEMO_CONFIRM=1 DEMO_ROSTER=$PWD/../secrets/demo-roster.md \
  perl -e 'alarm 600; exec @ARGV' npx playwright test -c demo/playwright.config.mjs --headed demo/decline-an-offer.spec.mjs
cd .. && node scripts/check_demo_gaps.mjs $D
node scripts/demo_narrated_mux.mjs $D demos/decline-an-offer/decline-an-offer-demo.mp4 \
  --seat agent=$D/agent.webm --seat second=$D/second.webm
python3 scripts/check_demo_assets.py
```

There is no fixture dry run: the spec opens the live caller page. To do it by hand, see [GUIDE.md](GUIDE.md).

## Before recording: UNVERIFIED

- Decline live: no recorded take has pressed it. The old `39-desk-decline` spec was removed before it was recorded (`git show 53621633^:e2e/demo/39-desk-decline.spec.mjs`).
- The missed-offer alert live. It appears when the desk's next presence beat (15 s) carries the server's `missed_offer` move (`DeskScreen.tsx`), so it may come up to about 35 s after the offer. The quiet stretch while the ring runs may exceed 3 s; `check_demo_gaps.mjs` lists it.
- `demo-agent-2` getting a General chat. Source says any Ready agent qualifies (the General queue needs no skills), and only the Specialists transfer has been recorded for that login.
- `offered_to` in `/api/queue/overview` while the offer is up (`console/monitor_api.py` `Waiting`).
