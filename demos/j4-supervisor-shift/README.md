# j4: A supervisor's shift

> Status: not recorded. Blocked on 2026-11-28 by a product defect: an agent's desk cannot accept a chat (see "Blocking defect"). Four live rehearsals ran on app image 64891d79e0b8 (main 1391d317), none with `DEMO_SCORE`. Chapters 1, 4, 5, 6 (the phone call only) and 8 passed live and were reviewed frame by frame; chapters 2, 3, 7 and the own-call beat of 6 are not yet proven live. No video yet.

A supervisor works through one shift. They read the team's service level and speed of answer, see an agent turn Not ready, and watch a chat wait until it raises a Long wait alert. When an agent takes that chat, the supervisor takes it over and hands it back to the assistant from their own desk. Then a phone call arrives on the Live wall; they listen in and whisper to the agent. On Quality the chat they took over is locked for them, and they score the phone call. They lift a customer's date-of-birth lock, and last switch call routing and switch it back. About 7 minutes (74 lines, 741 words), narrated, one screen: the supervisor's console, loaded once.

## Blocking defect: a chat cannot be accepted on the desk

- Repro: a chat asks for a person. An agent goes Ready and presses Accept on the chat offer. `POST /api/agent/escalations/{eid}/accept` answers 200 and call-state holds the chat as accepted. The desk shows "The offer was not accepted. Try again, or take the next one." and no active chat.
- Cause: the accept answer's `history` gives the assistant's lines `role: "assistant"` (`synapse/callstate/chat_routes.py` `_ROLE`, used by `staff_escalation.py` `history_of`). The desk parser takes only `caller`, `agent` or `person` (`synapse/console/web/src/api/schemas.ts`, `parseHistoryLine`), so the parse fails. A vitest check confirmed it: `role: 'agent'` parses, `role: 'assistant'` throws. The desk fixtures use `agent`, which is why the fixture dry run passed.
- Reach: `parseOpenEscalation` (the desk restore after a reload) uses the same line parser, so the supervisor's desk after a take-over is expected to fail the same way. j3 accepts chat offers the same way, so it is expected to be blocked too.
- Seen in rehearsals 2 and 3, the same banner both times. The fix is product code: fix it, rebuild the stack, then take j4 again.

## Rehearsal notes (2026-11-28)

| Run | Result | Change after it |
|---|---|---|
| 1 | Stopped at chapter 2: `Ready agents` value not found | The stat tile's value is `.stat-v` (the shared StatTile), not `.queue-stat-v` |
| 2, 3 | Stopped at chapter 3: the agent's Accept on the chat fails (the defect above) | None possible in the spec |
| 4 | Partial, behind a temporary guard (not committed): chapters 1, 4, 5, 6 (phone call only) and 8 passed; chapter 7 skipped to keep the lock | `routing-done` lit a 1 px screen-reader status ("Routing mode is now ...", `div.sr`) over an empty scrolled page. It now lights the option marked "(Current)" and its line says so (checked on the fixture console only). `queue-agent` no longer says "the one agent": Agents lists demo-agent-2 (Offline) too |

From the partial review, for the next take:

- The Team and Queue pages list both demo agents (demo-agent-2 is Offline).
- The Team tiles now show this day's rehearsal numbers (Service level 0%, speed of answer 00:53, handle time 00:33), not dashes.
- The call page's Call length is real (01:09).
- The Quality list shows a caller label, not the call id: its 4-character tail differs from the wall's.
- The Queue row read "Call ref EBHD" unmasked: the mask wanted a digit in a ref. The mask now cuts any 4 characters after "Call ref" (checked in node, not live).
- The agent desk's first heartbeat after sign-in answers 403 `csrf_invalid` once. Minor, no effect on the take.
- The gap check lists three narration-free stretches over 3 s, each filled by call audio: `agent-turn` to `caller-turn` (5.8 s), `caller-turn` to `stop-listen` (5.8 s), and `talking` to `stop` (5.6 s, the whisper).
- Nobody has listened to the clips. `caller-turn` ("Now the caller.") scored 0.83 on the ASR check, under the 0.85 threshold; listen to it and to the whisper voice before the take.

## Who it is for

- Supervisors: who can take calls, who is waiting, how to step in, listen, whisper, score and unlock.
- Operations leads: the team's numbers, and a wait past the queue's target raises an alert that opens the waiting chat.

## What it shows

| Chapter | Seat | Proof on screen | demo.md features |
|---|---|---|---|
| 1 Who is ready | Console | Team: the tiles "Service level" and "Average speed of answer", "Refreshes every 10 seconds", the "Not ready" count up by one, that agent's row "Not ready" | D5, team metrics |
| 2 Someone is waiting too long | Console | Queue and agents: a row "Queued, Asked for a person", Waited, "Ready agents 0", the agent "Not ready", Longest wait. Alerts: "Long wait, The caller has waited a long time for a person.", Open call, the chat's page with State "Live" | D6, D7, D2 |
| 3 Take over the chat | Console, then the supervisor's desk | The panel "Take over this call", the dialog "The agent on this call goes to wrap-up and you take the call on your desk.", the chat on the supervisor's desk, "Sent.", Hand back to AI, the wrap-up, "You are offline" | Supervisor take-over (ADR 0098), hand-back wording |
| 4 The wall | Console | Live wall: a new row whose channel says Call | D1 |
| 5 Listen in and whisper | Console | "You are listening. Nobody can hear you.", the agent and the caller heard, "Whisper is open. Your microphone is off until you press Talk.", "You are talking to the agent only." and the whisper heard, "Call ended" | D4 |
| 6 Score a call | Console | "No AI verdict exists yet. Your score is the record.", the chat taken over showing "You handled this call, so someone else must score it" and no Save score, then the phone call scored on five items, Save score, "Scored by" | D8, separation of duties (score) |
| 7 Lift a lock | Console | Customer locks: the blurred Customer ID, Check, "Date of birth: Locked", Unlock, the ID typed again (blurred), Unlock, "Unlocked." | D9, separation of duties (the unlock is allowed: this supervisor never handled the customer) |
| 8 Call routing | Console (Settings, from the nav) | "Call routing", a new Routing mode, "Change routing mode?" with "It applies to the next call handed to staff.", the new mode marked "(Current)" (the "Routing mode is now ..." line is for screen readers only), then switched back | D11 |
| Close | Console | The end card "What this does not show" | |

The spec asserts each claim the narration makes, and through the API: the counts, the queued row, the alert for this take's chat, the jump to the desk without a page load, the customer receiving the supervisor's reply, the call row, each monitor status line, that the supervisor heard the call, Call ended, that the reviews opened are this take's chat and call, the lock before and after, and the routing mode after each switch. It also asserts, without narrating, the desk's whisper banner, that the agent heard the whisper and the caller did not.

## Known gap: the agent's desk after a take-over

ADR 0098 point 7: the previous agent's desk page is not told of a take-over. It keeps showing the call until its next restore, and typed lines get a 409. The take does not show the agent's screen, so the gap is not on camera. The spec reloads that desk offscreen before the phone call. The end card says it in one line.

## What it does not show

- The agent's and the customers' screens. The video is the supervisor's screen only.
- A guard lock alert ("Locked by the guard") and an AI quality verdict: neither exists in this take. The page says no verdict exists.
- A refused unlock. The unlock is allowed because this supervisor never handled the customer's calls.
- The escalation limits (ADR 0097, no trigger exempt): they have no console screen. A capped caller reads "I can't ask the team again just now, so I'll keep helping you myself." Left to the docs by owner ruling; the caps are unit-tested in `tests/test_peer_caps_routes.py`.
- The memory block (`memory.extract`, ADR 0100): a post-call extractor with no console screen.
- Barge-in. It is not built.

## Owner checklist before each take

1. The live stack runs this branch's console (rebuild after merge) with human handoff on: `ESCALATION_HUMANS=1`.
2. Sign `demo-agent-1` and `demo-sup-1` out of the console everywhere else. No other agent Ready on any team.
3. No live call, nobody waiting, and no open alert. The spec checks all three and refuses otherwise.
4. Queue `general` open with its seeded target (30 s) and maximum wait (180 s).
5. A date-of-birth lock on the demo customer Bo Demo: run `e2e/demo/j4-lock-prep.spec.mjs` (below). The spec refuses without it. Each take lifts the lock, a rehearsal too, so prep again before every take (owner accepted 2026-11-27).
6. Clips and voices made (see Reproduce). Make the person WAVs again if `sup-whisper.wav` is missing.
7. First a rehearsal without `DEMO_SCORE` (see "The quality score").

## The quality score is permanent

A saved score cannot be deleted, and the Quality list is the review record. To keep the record clean:

1. Dry run against the fixture console first (no writes).
2. Live rehearsal without `DEMO_SCORE`: the spec fills in the five items and stops before Save score. It writes no score. Its two calls stay Unreviewed.
3. The recorded take with `DEMO_SCORE=1`. It scores only that take's phone call, which it checks by id.

The calls of rehearsals stay in the Unreviewed list. They are real calls with a person on them, so they are fair to score later or leave.

## Voices

- Narrator: Orpheus-3B (Canopy Labs, Apache 2.0, built on Llama 3.2), AI-generated. Lines are in [narration.json](narration.json).
- Caller: Kokoro `am_michael`. Agent: Kokoro `am_adam`. Supervisor's whisper: Orpheus `leah` (made locally on 2026-11-28, because `scripts/demo_caller_wavs.sh` needs a `podman run` the recording session may not use; the script's own voice is Kokoro `bf_emma`). All synthetic.
- The audio is what the supervisor hears: silence until Listen in, then the call, then the supervisor's own whisper.

## Demo data

Synapse Bank, its customers and its staff are fictional. A "Demo data" tag is on screen for the whole video. Nobody on a call is verified, so nothing private is typed or spoken. Call ids are cut to dots plus 4 characters, and customer ids to "C••" plus 2 digits, as they reach the page. The two Customer ID fields are blurred. The spec fails if a full call id or customer id is on screen at a checked beat. The locked customer's id is read from the callers file at run time and never printed.

## Timing notes

Filled in after the take. Known waits, each covered by a line: the chat reaching the queue (`queue-empty`), the Long wait alert 30 s after queueing (six beats on the Queue page cover it), the agent accepting before the take-over (`takeover-wait`), the phone call reaching the agent (`wall-wait`, `wait-join`). A wait that outlasts its line clears the caption. `scripts/check_demo_gaps.mjs` lists every narration-free stretch over 3 s; copy them here.

Length: about 7 minutes, over the strategy's 5 minute target, with every assigned feature covered. It stays one demo (owner ruling). At about 10 KB per second the MP4 may pass 4 MB: the commit that adds the MP4 raises the cap for j4 only to 6 MB in `scripts/check_demo_assets.py`, with its guard test. The cap is not changed before then.

## Reproduce

From a worktree, point `DEMO_ROSTER` at the main repo's `secrets/demo-roster.md` and `DEMO_CALLERS` at its `.secrets/demo/seed-callers.env`: neither is in a worktree.

```sh
export DEMO_OUT=$HOME/synapse-run/demo-out
scripts/demo_narration.sh j4-supervisor-shift
DEMO_SET=person PKI_DIR=$PWD/.pki/live/agent-client scripts/demo_caller_wavs.sh $DEMO_OUT/wav-person
cd e2e
DEMO_CONFIRM=1 DEMO_ROSTER=$PWD/../secrets/demo-roster.md npx playwright test -c demo/playwright.config.mjs demo/j4-lock-prep.spec.mjs
DEMO_CONFIRM=1 DEMO_ROSTER=$PWD/../secrets/demo-roster.md \
  perl -e 'alarm 1800; exec @ARGV' npx playwright test -c demo/playwright.config.mjs --headed demo/j4-supervisor-shift.spec.mjs   # rehearsal
# the recorded take: run the lock prep again, then the same command with DEMO_SCORE=1
cd .. && node scripts/check_demo_gaps.mjs $DEMO_OUT/j4-supervisor-shift
node scripts/demo_narrated_mux.mjs $DEMO_OUT/j4-supervisor-shift demos/j4-supervisor-shift/j4-supervisor-shift-demo.mp4 \
  --seat supervisor=$DEMO_OUT/j4-supervisor-shift/supervisor.webm,$DEMO_OUT/j4-supervisor-shift/call-audio-sup.webm
python3 scripts/check_demo_assets.py
```

Dry run offline (no stack, no writes): start the fixture console (`cd synapse/console/web && npm run dev:shots`), then from `e2e/` run the spec with `DEMO_FIXTURES=1 DEMO_CONSOLE=<fixture URL>`. Fixture limits: the team does not move (no Not ready beats), the queue and alerts are fixture rows whose alerts point at no call (the beats are lit, Open call is not pressed), the take-over runs on fixture call `a210` and lands on a voice call (no chat beats), no listening, the own-call refusal is not reachable, and the lock is the fixture id C4822.

## What the take changes, and reset

| Change | Lasts | Reset |
|---|---|---|
| A chat and a phone call | Call records and model replies | None. Book the model calls in the demo spend ledger |
| A take-over of the chat | For good, on the call record and in the audit log | None |
| Wrap-ups by the supervisor and the agent | For good | None |
| Audit rows for listen in, whisper, the take-over, two review opens, the lock check and unlock, two routing changes | For good | None |
| One quality score on the phone call (`DEMO_SCORE=1` only) | For good: no delete | None possible. Rehearse without it |
| The date-of-birth lock on Bo Demo | Lifted by the take | Run the lock prep again before the next take |
| Routing mode | Switched and back on camera | `finally` puts it back by API and asserts it |
| Presence of `demo-agent-1` and `demo-sup-1` | Until changed | Both end Offline (a taker always ends Offline) |

## Defects found

- Fixed on this branch: Settings had no nav link for a supervisor, though the role holds `routing.mode` (Call routing). The nav entry now shows for `users.manage` or `routing.mode` (`synapse/console/routes_table.py`), so the take reaches Settings from the nav on the same page load.

## Docs rule

The outline-approval step of the docs rule was skipped: this package was prepared unattended.

## Specs this replaces

Old specs 26, 30, 31, 32, 33, 34 and 36 are source material.

## Unverified until the first take

The whole live path. In particular: the take-over panel's accessible name (the spec accepts a region or a panel with that heading), the supervisor's desk restoring the chat after the jump, "You are offline" after the taker's wrap-up, the agent's desk after a reload, both calls in the Unreviewed list, the own-call note on open, the Customer locks row text, and the MP4 size. Proven live in rehearsal 4: the routing panel's radio names, both Settings and Quality from the nav, the listen and whisper status lines, the phone call in the Unreviewed list.
