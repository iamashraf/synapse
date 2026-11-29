# Transfer and coach

> Status: recorded 2026-11-28 (rec-b4): take 2, 2:56, 1.8 MB, after rehearsal 3. See Takes.

One phone call moves between people. An agent takes it and transfers it to the Specialists queue. A Specialists agent picks it up, the supervisor whispers to that agent, then takes the call over on their own desk and hands it back to the assistant. 2:56 (30 lines), narrated, three screens in turn: the first agent's desk, the Specialists agent's desk, then the supervisor's console.

## Seats

| Seat | Login | On camera |
|---|---|---|
| Agent desk | agent `demo-agent-1` | Chapter 1 |
| Specialists desk | agent `demo-agent-2` | Chapter 2 |
| Supervisor | supervisor `demo-sup-1` | Chapter 3 |
| Caller | none (help page, voice) | Never |

`demo-agent-2` must stay on the call until the take-over: closing that page drops its audio, and the call goes back to the AI 20 s later. So its page stays open, and the mux shows only its own lines: `--cut specialist=seat-specialist..` starts the seat at its chapter card, and the per-seat end trim ends it after its last line. Its page loads first, so its sync marker is the earliest; the seats play in the order the spec takes their markers (agent, specialist, supervisor). Its chapter card is drawn and kept once agent 2 is Ready (before the transfer), so the cross-fade into seat 2 shows the card, not the offer ringing under it.

## Chapters

| Time | Chapter | Proof on screen | Function ids |
|---|---|---|---|
| 0:00 | Title | Title card | |
| 0:08 | 1 Move the call | "Away: Break", Ready, a "Voice call offer" with Summary "The caller asked for a person.", Accept, Join audio, "You are on the call.", Transfer, the dialog "Transfer to another queue" with "The customer waits in the new queue. You move to wrap-up.", Specialists, "Transferred to Specialists." | DK1, DK2, AG6, DK4, DK5 |
| 1:06 | 2 Take the transfer | A "Voice call offer" with "Transferred from General", Accept, Join audio, "You are on the call." | DK2, DK5 |
| 1:23 | 3 Coach, then take over | The call's page: Whisper to agent, "Whisper is open. Your microphone is off until you press Talk.", Talk, "You are talking to the agent only." and the whisper heard, Stop monitoring, "Take over this call", the dialog "The agent on this call goes to wrap-up and you take the call on your desk.", the call on the supervisor's desk, Join audio, "You are on the call.", Hand back to AI, Resolved and Save wrap-up, "You are offline" | SV2, SV4, SV5, DK4, DK6 |
| 2:47 | Close | End card "Try it" | |

Asserted off camera, never narrated: the Specialists offer's Trigger "Transferred"; the Specialists desk shows "A supervisor is whispering to you. The caller cannot hear it." and hears the whisper (DK8); the caller does not hear it; the jump to the desk is a router navigation (no reload); no call id is on the supervisor's screen.

## Not shown

- Listen in (silent listening): the chapter goes straight to Whisper to agent.
- The Live wall row: the supervisor's page opens at the call.
- The voices of the agent and the caller: the first desk's microphone is silent and only the supervisor's page records audio. The only voice heard is the whisper.
- The first agent's Save wrap-up after the transfer (it is saved off camera, ADR 0090).
- The Specialists desk's whisper banner: the seats play one after another, and that desk's seat ends before the supervisor's starts. The banner is asserted off camera.
- The Specialists desk after the take-over: that page is not told (ADR 0098 point 7). The spec reloads it off camera.

## Owner steps before each take

1. The stack runs with human handoff on: `ESCALATION_HUMANS=1`. The demo seed adds the `specialists` queue.
2. Sign `demo-agent-1`, `demo-agent-2` and `demo-sup-1` out of the console everywhere else.
3. No agent Ready on any team, no live call and nobody waiting. The spec checks all three and refuses otherwise.
4. Queues `general` and `specialists` open, ring time 20 s (seeded). The spec refuses if the offer or the voice grace beats do not fit (`DEMO_RING_S` if you raised the ring).
5. The person WAVs exist: `DEMO_SET=person scripts/demo_caller_wavs.sh $DEMO_OUT/wav-person` (needs `person.wav` and `sup-whisper.wav`). The whisper says "Remember to ask which date the charge was on."

## Demo data

Synapse Bank, its customers and its staff are fictional. A "Demo data" tag is on screen for the whole video. Nobody on the call is verified, so nothing private is typed or spoken. On the supervisor's page call ids are cut to dots plus 4 characters as they reach the page (j4's mask), and the spec fails if a full id is on screen.

## What a take changes

| Change | Lasts | Reset |
|---|---|---|
| One phone call with model replies | Call record | None. Book the model calls in the demo spend ledger |
| A transfer and a take-over | For good, on the call record and in the audit log | None |
| Wrap-ups by `demo-agent-1` (transferred), `demo-agent-2` and `demo-sup-1` | For good | None |
| Audit rows for the whisper and the take-over | For good | None |
| Presence of the three logins | Until changed | The spec ends both agents Offline and asserts it; a taker ends Offline by design (ADR 0098 point 9) |

## Reproduce

From a worktree, point `DEMO_ROSTER` at the main repo's `secrets/demo-roster.md`.

```sh
export DEMO_OUT=$HOME/synapse-run/demo-out
scripts/demo_narration.sh transfer-and-coach
DEMO_SET=person PKI_DIR=$PWD/.pki/live/agent-client scripts/demo_caller_wavs.sh $DEMO_OUT/wav-person
cd e2e && DEMO_CONFIRM=1 DEMO_ROSTER=$PWD/../secrets/demo-roster.md \
  perl -e 'alarm 900; exec @ARGV' npx playwright test -c demo/playwright.config.mjs --headed demo/transfer-and-coach.spec.mjs
cd .. && node scripts/check_demo_gaps.mjs $DEMO_OUT/transfer-and-coach
node scripts/demo_narrated_mux.mjs $DEMO_OUT/transfer-and-coach demos/transfer-and-coach/transfer-and-coach-demo.mp4 \
  --seat agent=$DEMO_OUT/transfer-and-coach/agent.webm \
  --seat specialist=$DEMO_OUT/transfer-and-coach/specialist.webm --cut specialist=seat-specialist.. \
  --seat supervisor=$DEMO_OUT/transfer-and-coach/supervisor.webm,$DEMO_OUT/transfer-and-coach/call-audio-sup.webm
python3 scripts/check_demo_assets.py
```

There is no fixture dry run: the spec opens the live caller page. To do it by hand, see [GUIDE.md](GUIDE.md).

## Takes

| Run | Result |
|---|---|
| Rehearsal 1 | Failed in seat 2: "You are on the call." also matched the caption. The locator is now scoped to the desk |
| Rehearsal 2 | Passed, 2:20, 1.6 MB muxed with `--cut specialist=seat-specialist..`. Gaps ok (smallest 1.10 s; 3.3 s before the offer, 5.6 s while the whisper plays). Agent 2 accepted with 8 s of ring left. The cross-fade into seat 2 showed the offer ringing before the card |
| Take 1 | Failed, not a product defect: the kept card, drawn before agent 2 went Ready, took the Ready click. The card is now drawn after Ready |
| Rehearsal 3 (rec-b4) | First refused before any call: with new narrator clips the transfer to agent 2's Accept needed 20.9 s of a 20 s ring. Three lines were cut (`transfer-pick`, `transferred`, `seat-specialist`), now 17.5 s. Then passed, 2:56. The cross-fade into seat 2 shows the kept card |
| Take 2 (rec-b4) | Accepted, 2:56, 1.8 MB. Gaps ok (smallest 1.11 s; 5.6 s while the whisper plays). Speech-to-text of the published audio matches the narration and the whisper |

Proven live in rehearsal 2, and again in take 2 (with the kept seat 2 card drawn after Ready): the voice transfer (dialog, `desk-wrapup-transferred`, "Transferred from General", Trigger "Transferred"), agent 2's seat cut by cue, the whisper heard by agent 2 and not by the caller, the voice take-over with Join audio inside the 20 s grace, seat 1's late marker and the silent microphone.

## Source

Built from the old j3 (transfer) and j4 (whisper, take-over, id mask) packages: `git show 85d2e387:demos/j4-supervisor-shift/README.md` and the specs next to it. j4's known cosmetic imperfections are avoided: small cells and status lines are lit with a 2 to 4 px pad, no saving button or screen-reader-only status is lit, and the off-camera checks run after their beat.
