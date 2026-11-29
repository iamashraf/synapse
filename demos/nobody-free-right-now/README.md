# Nobody free right now

> Status: written 2026-11-28, not recorded yet. No live run. Plan id CX11 (functions CU7, VO5, SV8).

A customer asks for a person while nobody is Ready. The supervisor sees the chat wait in the queue. The customer hears the fixed queue lines, types "carry on", and the assistant helps again. About 1:30, narrated, two screens in turn, one chat.

## Seats

| Seat | Login | On camera |
|---|---|---|
| Supervisor | supervisor `demo-sup-1`, page Queue and agents (`/queue`) | Chapter 1 |
| Customer | none (help page, default line) | Chapter 2 |
| Desk | agent `demo-agent-1`, Away for the whole take | Never |

The customer page is open from the start, but its sync marker is taken after chapter 1. So the mux plays the supervisor first, then the same chat on the customer's screen. The customer's press of "Talk to a person" happens off camera, under the line "Now a customer asks for a person". Chapter 2 opens on that chat as it stands. Its page is open from the start; its marker is taken late on purpose, and the mux cuts each seat's video before its marker (as `transfer-and-coach`'s first seat).

## Why one agent is signed in (plan correction)

The plan says "all demo agents Offline". The code makes that a different demo. `open_escalation` (`synapse/escalation/machine.py`) checks for any signed-in agent first. With every agent Offline it says the `nobody` line at once ("There's no one on the team free right now, so I'll keep helping you myself."): no queue row, no wait, no carry on. So `demo-agent-1` is signed in and Away (Break) off camera. Its page stays open, because a desk with no heartbeat for 45 s counts as signed out.

## Chapters (planned)

| Chapter | Proof on screen | Function ids |
|---|---|---|
| Title | Cold card, title card | |
| 1 Nobody is Ready | "Nobody is waiting.", the tile Ready agents 0, one agent row "Not ready", then the chat's row with "Queued" and "Asked for a person" | SV8 |
| 2 Carry on with the assistant | "I want to talk to a person.", the line "I'll get a member of our team for you. It may take a minute or two.", the alert "Waiting for a person" with "A person will join this chat soon.", a second message, the notice "Our team hasn't picked up yet, and I can't help while you wait. You can keep holding, or say carry on and I'll help you myself. You can also start a chat or call back later.", "Carry on, please.", the alert gone, a new assistant reply | CU7, VO5 |
| Close | End card "Try it" | |

Asserted off camera, never narrated: the chat leaves the supervisor's waiting list after "carry on".

## Caveats

- **The offer Summary is a fixed sentence.** No offer is made in this demo (nobody is Ready). When one is made, its Summary comes from `person_note` (`synapse/callstate/staff_escalation.py`), not from a model.
- **No queue place.** Call-state never sends `queue_position`, so the alert shows "A person will join this chat soon.", never "You are number N in the queue."
- **The alert's button does not cancel.** "Keep chatting with the assistant" only hides the alert on the page (`dismissQueue` in `customer/src/state/useCaller.ts`). The chat stays queued. The real cancel is the typed phrase: `is_cancel` in `synapse/workers/waiting.py` matches a closed set ("carry on", "never mind", "cancel that" and others). The demo types it and never presses the button.
- **The notice is said once per wait.** The first message while waiting gets the notice and no model reply. Later messages get nothing until the wait ends.

## Not shown

- The queue running out: after 180 s (General `max_wait_s`) the assistant says "I'm sorry, the team is still busy. I'll carry on helping you, and you can ask again at any time." The take ends long before.
- The reassure line "Thanks for waiting. You're still in the queue for the team." It comes 45 s into the wait. It may already be in the chat when chapter 2 starts; it is not narrated.
- Hold music or a hold control: neither is built.
- The "nobody" line with every agent Offline (see above).

## Owner steps before each take

1. The stack runs with `ESCALATION_HUMANS=1` (`deploy/compose.demo.yaml`).
2. Sign `demo-agent-1` and `demo-sup-1` out of the console everywhere else. No other agent signed in on any team.
3. Nobody waiting and no live call. The spec checks the waiting list and that nobody is Ready.
4. Queue `general` open (seeded `always`).
5. Clips made (see Reproduce). No reseed.

## Before recording (UNVERIFIED)

1. UNVERIFIED: the chat shows the fixed lines (the queued line, the notice) as assistant bubbles. `speak_answer` and `gate` say them with `session.say`; no recorded chat take asserted their text.
2. UNVERIFIED: the alert goes after "carry on". From source: the cancel closes the escalation, `person_state` turns None, the stream sends `ai`, and the page drops the alert (`frames.ts`, `machine.ts`). Never run live.
3. UNVERIFIED: the assistant's reply to "Carry on, please." The gate lets that turn through, so the model answers it. Its words are not asserted, only that a reply comes.
4. UNVERIFIED: the Queue page's agent row reads "Not ready" for an Away agent (presence `not_ready`), and it lists only signed-in agents.
5. UNVERIFIED: the assistant calls `request_human` on the first "I want to talk to a person." on the default line. `supervisor-shift` nudged after 45 s; this spec does not, and fails after 120 s instead.

## Demo data

Synapse Bank, its customers and its staff are fictional. A "Demo data" tag is on screen for the whole video. No customer ID, PIN, code or card number is typed, shown or spoken.

## What a take changes

| Change | Lasts | Reset |
|---|---|---|
| One customer chat with model replies | Call records | None. Book the model calls in the demo spend ledger |
| One cancelled escalation | For good | None needed |
| Presence of `demo-agent-1` | Until changed | The spec ends it Offline, also after a failure |

Escalations count against the per-peer cap (60 per hour, shared by every demo caller).

## Reproduce

From a worktree, point `DEMO_ROSTER` at the main repo's `secrets/demo-roster.md`.

```sh
export DEMO_OUT=$HOME/synapse-run/demo-out
scripts/demo_narration.sh nobody-free-right-now
cd e2e && DEMO_CONFIRM=1 DEMO_ROSTER=$PWD/../secrets/demo-roster.md \
  perl -e 'alarm 900; exec @ARGV' npx playwright test -c demo/playwright.config.mjs --headed demo/nobody-free-right-now.spec.mjs
cd .. && node scripts/check_demo_gaps.mjs $DEMO_OUT/nobody-free-right-now
node scripts/demo_narrated_mux.mjs $DEMO_OUT/nobody-free-right-now demos/nobody-free-right-now/nobody-free-right-now-demo.mp4 \
  --seat supervisor=$DEMO_OUT/nobody-free-right-now/supervisor.webm --seat customer=$DEMO_OUT/nobody-free-right-now/customer.webm
python3 scripts/check_demo_assets.py
```

There is no fixture dry run: the spec opens the live caller page. To do it by hand, see [GUIDE.md](GUIDE.md).

## Takes

| Run | Result |
|---|---|
| none | Not recorded yet |

## Source

Queue page selectors from `supervisor-shift` (recorded). Chat selectors from `a-person-takes-over` (recorded). Facts from `synapse/escalation/machine.py`, `synapse/workers/waiting.py`, `synapse/workers/human.py`, `synapse/workers/lines.py` and `synapse/workers/escalation_lines.py`.
