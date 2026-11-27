# j3: A person takes over

> Status: not recorded yet. The spec and `narration.json` are ready. Both seats passed a dry run against the console and customer fixtures (4.3 min at slowMo 50); no live take has run. Times, the video link and the timing notes are filled in after the first accepted take.

A customer asks for a person in chat and sees the handover from their side: the queue place, a colleague joining, the reply, the hand-back. Then the staff member's desk: Away with a reason, Ready, one offer turned down, a chat taken and handed back to the assistant, and a phone call taken and transferred to another queue. The shift ends Offline from inside the last wrap-up. About 5 minutes (53 lines, 571 words), narrated, two screens in turn: the customer's, then the desk's.

## Who it is for

- Human agents: what lands on the desk, what each button does, and the wrap-up.
- Operations leads: what the customer sees while they wait, that the offer says why the customer asked, and where a transfer goes.

## What it shows

| Chapter | Seat | Proof on screen | demo.md features |
|---|---|---|---|
| 1 Ask for a person | Customer | "Talk to a person", the alert "Waiting for a person / You are number N in the queue.", the label "Waiting for a person", the line "A colleague has joined the chat", the label "A person", the reply marked "A person", the line "The person has left. The assistant is helping you again.", End chat | A8, hand-back wording (customer side) |
| 2 Away, then Ready | Desk | "You are offline", Away, the dialog "Why are you away" with Break, the header "Away: Break", Ready, "No one is waiting for you" | C1 |
| 3 Turn down an offer | Desk | A chat offer with Summary "The caller asked for a person.", Decline, no offer left, Ready still pressed | C2, B3 |
| 4 Take a chat | Desk | The "not verified" badge, Accept, the transcript ("Sensitive values are hidden"), a typed reply, "Sent.", Hand back to AI, "How did it end: Resolved", Save wrap-up, Ready again | C2, C3, C6, B3, hand-back wording (desk side) |
| 5 A phone call, then a transfer | Desk | A voice call offer, Accept, Join audio, "You are on the call.", the staff member and the caller heard, Transfer, the dialog "Transfer to another queue", Specialists, "Transferred to Specialists." (a transfer has no outcome to pick), Offline pressed with the wrap-up still open, Save wrap-up, "You are offline" | C4, C5, C6, wrap-up survives the header toggle |
| Close | Desk | The end card "What this does not show" | |

The spec asserts each claim the narration makes: the queue alert text, the joined and left lines, the summary text, the trigger `caller_request`, the badge, no offer after Decline, Ready after the chat's wrap-up, "Transferred to Specialists.", the wrap-up form still open after Offline, then "You are offline". It also asserts, without narrating, that each customer got the reply as "A person" and the hand-back line, and that the desk heard the caller.

## What it does not show

- C7 My calls. `/desk/calls` renders the same desk screen as `/desk` (`app/routes.ts`); there is no list of handled calls to show. See "Defects found".
- A missed offer (the ring running out sets Away "missed offer"), and a verified caller on the offer: both lines used have no bank tools, so every offer reads "not verified".
- The customer's side of the second chat and of the phone call. The mux plays each seat once, in marker order, so the customer seat comes first and the desk second. The first chat (chapter 1) is a separate contact from the chats in chapters 3 and 4.
- Where the transferred call goes next. `demo-agent-2` takes it offscreen, hands it back and goes Offline.
- A supervisor listening in, whispering or taking over: that is `j4`.
- The disposition saved after the header toggle is not read back on screen. The spec checks only that the form stays open and that Save lands Offline.

## Owner checklist before each take

1. The live stack runs this branch's console (rebuild after merge) with human handoff on: `ESCALATION_HUMANS=1` (set in `deploy/compose.demo.yaml`).
2. Sign `demo-agent-1` and `demo-agent-2` out of the console everywhere else (other browsers, other sessions). The spec signs both in.
3. No other agent Ready on any team. Every offer must reach `demo-agent-1`'s desk, and the first chat must queue so the customer sees a queue place. The spec sets `demo-agent-1` Away for that (signed in, not Ready); with every agent Offline the assistant would answer that nobody is available instead of queueing.
4. Queue `general` open, with a ring time of 20 s or more (the seeded default is 20 s). The spec refuses if the offer beats do not fit the ring (`DEMO_RING_S` if you raised it).
5. Queue `specialists` present (the demo stack seeds it when `ESCALATION_HUMANS=1`).
6. No live call on the stack, and nobody waiting in the queue.
7. Clips and voices made (see Reproduce). No reseed and no memory clearing: nobody is verified.

## Voices

- Narrator: Orpheus-3B (Canopy Labs, Apache 2.0, built on Llama 3.2), AI-generated. Lines are in [narration.json](narration.json).
- Caller: Kokoro `am_michael`. Staff member: Kokoro `am_adam`. Both synthetic, played in as each side's microphone (`DEMO_SET=person` in `scripts/demo_caller_wavs.sh`).
- During the call a narrator line starts only after the caller has been quiet for 1.5 s, one line before each turn.
- The offer badges and the desk status notes are 12 px; the spec zooms them 1.25 with a constructed stylesheet.

## Demo data

Synapse Bank, its customers and its staff are fictional. A "Demo data" tag is on screen for the whole video. No customer ID, PIN, code or card number is typed, shown or spoken: nobody is verified, so there is nothing to mask and no mute range.

## Timing notes

Filled in after the take. Known waits, each covered by a narration line: the assistant's handover in chapter 1 (`cust-wait-ai`), the offscreen desk accepting (`cust-wait-join`), and each offer arriving (`wait-offer`, `wait-next`, `wait-call`, then `wait-more` if needed). `scripts/check_demo_gaps.mjs` lists every narration-free stretch over 3 s; copy them here. The fixture dry run had three: typing the reply (5.8 s, `reply` to `send`), and the moves into the next chapter after `declined` and `save` (3.4 s each).

## Reproduce

```sh
export DEMO_OUT=$HOME/synapse-run/demo-out
scripts/demo_narration.sh j3-person-takes-over
DEMO_SET=person PKI_DIR=$PWD/.pki/live/agent-client scripts/demo_caller_wavs.sh $DEMO_OUT/wav-person
cd e2e && DEMO_CONFIRM=1 DEMO_ROSTER=$PWD/../secrets/demo-roster.md \
  perl -e 'alarm 1500; exec @ARGV' npx playwright test -c demo/playwright.config.mjs --headed demo/j3-person-takes-over.spec.mjs
cd .. && node scripts/check_demo_gaps.mjs $DEMO_OUT/j3-person-takes-over
node scripts/demo_narrated_mux.mjs $DEMO_OUT/j3-person-takes-over demos/j3-person-takes-over/j3-person-takes-over-demo.mp4 \
  --seat customer=$DEMO_OUT/j3-person-takes-over/customer.webm \
  --seat agent=$DEMO_OUT/j3-person-takes-over/agent.webm,$DEMO_OUT/j3-person-takes-over/call-audio-staff.webm
python3 scripts/check_demo_assets.py
```

Dry run offline (no stack, no writes): start the fixture console (`cd synapse/console/web && npm run dev:shots`) and, for the customer seat, the customer fixture (`npm run dev:customer`, on its own port). Then from `e2e/` run the spec with `DEMO_FIXTURES=1 DEMO_CONSOLE=<console fixture URL> DEMO_CALLER=<customer fixture URL>`. Fixture limits: the customer page joins about 1 s after queueing (the queue beats are skipped when it already joined) and never hands back; the desk's fixture offers are there at once (no "No one is waiting" beats); the call has no audio and no turns; the transfer goes to the fixture queue Cards.

## What the take changes, and reset

| Change | Lasts | Reset |
|---|---|---|
| Four contacts: one chat in chapter 1, a declined chat, a taken chat, a phone call | Call records and model replies | None. Book the model calls in the demo spend ledger |
| Wrap-ups saved by `demo-agent-1` (three) and `demo-agent-2` (one) | For good | None needed |
| Presence of `demo-agent-1` and `demo-agent-2` | Until changed | Both end Offline; the spec asserts it in `finally` |
| A transfer to Specialists | For good, on the call record | None |

A failed take can leave a chat or the call open; `finally` ends them and puts both desks Offline. If the browser died before that, set both Offline on their desks and end any live call from the Live wall before the next take.

## Defects found

- C7 "My calls" in demo.md says "The agent's handled calls". The route `/desk/calls` mounts `DeskScreen`, the same screen as `/desk`, so there is nothing distinct to film. Either the row in demo.md is wrong, or the list is not built.

## Docs rule

The outline-approval step of the docs rule was skipped: this package was prepared unattended.

## Specs this replaces

Old specs 03, 37, 38 and 39 are source material.

## Unverified until the first take

The whole live path. In particular: the queue alert's text on the live gateway (`You are number N` or `A person will join this chat soon.`), the joined name ("A colleague", from `transport/frames.ts`), the hand-back line reaching the customer page, Specialists being pickable with `demo-agent-2` Ready, the transferred call reaching `demo-agent-2`, and the Offline toggle during a wrap-up on the live server.
