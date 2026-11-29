# After hours

> Status: **blocked: needs an owner step.** Written 2026-11-28, not recorded yet. No live run. Plan id CX12 (function AG8). Queue hours have no console screen, no CLI and no HTTP route, so the owner must edit two rows in call-state's database before the take and restore them after.

Outside a queue's hours, a customer who asks for a person is told the team isn't available, and nobody is left waiting. Later, a staff member who tries to transfer a chat sees the closed queue marked "Closed now" and cannot pick it. About 1:15, narrated, two screens in turn, two chats.

## Seats

| Seat | Login | On camera |
|---|---|---|
| Customer | none (help page, default line) | Chapter 1 |
| Desk | agent `demo-agent-1` | Chapter 2 |
| Second customer | none (help page) | Never |

## Why two states, one owner edit

The two halves need different queue states at different times:

| Chapter | Needs | Why (from code) |
|---|---|---|
| 1 | General closed, and someone signed in | `open_escalation` (`synapse/escalation/machine.py`) checks for a signed-in agent first (`nobody`), then the hours (`outside_hours`). So `demo-agent-1` stays signed in and Away |
| 2 | General open, Specialists closed | The desk needs a live chat from General. The Transfer dialog lists every other queue, and shows "Closed now" for one outside its hours (`TransferDialog.tsx`) |

One edit covers both: General opens at a set time a few minutes ahead (`DEMO_GENERAL_OPENS`), and Specialists stays closed all day. The spec runs chapter 1 before that time, waits off camera, then runs chapter 2. The desk page is open from the start; its marker is taken late on purpose, and the mux cuts each seat's video before its marker (as `transfer-and-coach`'s first seat).

## Owner steps before the take

1. The stack runs with `ESCALATION_HUMANS=1` and `SYNAPSE_DEMO_SEED=1` (the seed adds the Specialists queue).
2. Sign `demo-agent-1` out of the console everywhere else. No other agent signed in or Ready. No live call, nobody waiting.
3. Run this before 23:30 UTC. It sets General to open 10 minutes from now (UTC, today only) and Specialists closed, and prints the time:

```sh
CS=$(podman ps --format '{{.Names}}' | grep callstate)   # check it names exactly one container
podman exec -i "$CS" python - <<'EOF'
import datetime as dt, json, sqlite3
now = dt.datetime.now(dt.timezone.utc)
opens = (now + dt.timedelta(minutes=10)).strftime("%H:%M")
day = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")[now.weekday()]
db = sqlite3.connect("/state/state.db", timeout=10)
with db:
    db.execute("UPDATE queues SET hours = ?, tz = 'UTC' WHERE qid = 'general'", (json.dumps({day: [[opens, "23:59"]]}),))
    db.execute("UPDATE queues SET hours = ?, tz = 'UTC' WHERE qid = 'specialists'", (json.dumps({}),))
print("DEMO_GENERAL_OPENS=" + opens)
for row in db.execute("SELECT qid, hours, tz FROM queues ORDER BY qid"):
    print(row)
EOF
```

4. Start the take within 5 minutes, with `DEMO_GENERAL_OPENS` set to the printed time. The spec refuses unless that time is 4 to 25 minutes away.

How it works: hours live in the `queues` table of `/state/state.db` (volume `callstate_state`), column `hours` as JSON text, with `tz`. `parse_hours` (`synapse/escalation/hours.py`) reads `"always"` or a day map of `[start, end]` windows. An empty map `{}` is closed all week. The engine reads the row on every new escalation and every transfer list, so no restart is needed (from source; UNVERIFIED live).

Checked offline (2026-11-28, no stack): both snippets ran against a scratch database built by `EscalationStore`, on a second connection. Read back through the store, General was closed then and open 11 minutes later, Specialists was closed, `queue_for("front_door")` stayed `general`, and the restore read `"always"` and open for both.

## Restore after the take (owner, always)

Run it even after a failed take. Both queues go back to the seeded `"always"` (the JSON string, with its quotes):

```sh
CS=$(podman ps --format '{{.Names}}' | grep callstate)
podman exec -i "$CS" python - <<'EOF'
import json, sqlite3
db = sqlite3.connect("/state/state.db", timeout=10)
with db:
    db.execute("UPDATE queues SET hours = ?, tz = 'UTC' WHERE qid IN ('general', 'specialists')", (json.dumps("always"),))
for row in db.execute("SELECT qid, hours, tz FROM queues ORDER BY qid"):
    print(row)
EOF
```

Expect `('general', '"always"', 'UTC')` and `('specialists', '"always"', 'UTC')`. Until this runs, General closes again at 23:59 UTC and stays closed, which breaks every other desk demo. A call-state restart does not restore it: the seed writes the queues only on a fresh database.

## Chapters (planned)

| Chapter | Proof on screen | Function ids |
|---|---|---|
| Title | Cold card, title card | |
| 1 The team is closed | "Talk to a person", "I want to talk to a person.", the line "Our team isn't available at the moment, so I'll keep helping you myself.", no "Waiting for a person" alert | AG8 |
| 2 Closed now | Ready, a "Chat offer", Accept, Transfer, the dialog "Transfer to another queue" with Specialists marked "Closed now", the Transfer button blocked ("Pick a queue first."), Keep the call, Hand back to AI, "How did it end: Resolved", Save wrap-up | AG8, DK2, DK5, DK6 |
| Close | End card "Try it" (an owner step) | |

## Caveats

- **The offer Summary is a fixed sentence.** The chapter 2 offer's Summary comes from `person_note` (`synapse/callstate/staff_escalation.py`), not from a model. It is not narrated.
- **No queue place.** Call-state never sends `queue_position`, so a queued chat shows "A person will join this chat soon.", never a place in the queue.
- **The edit is not audited.** `save_routing` would log each change (`log_change`), but it has no caller. The raw `UPDATE` skips the routing change log.
- **The line says "isn't available", not "closed".** The narration quotes the line as it is. The word "Closed now" appears only in the desk's Transfer dialog.

## Not shown

- Editing hours on a screen: there is none (`demo_run_guide_agents-and-desk.md` AG8; no console feature reads `hours`).
- Opening hours spoken to the customer: the closed line names no times.
- A voice call after hours.

## Before recording (UNVERIFIED)

1. UNVERIFIED: the call-state container name (`grep callstate`) and that its image has `python` (its healthcheck uses it).
2. UNVERIFIED: a write from a second SQLite connection is seen by call-state at once. From source the engine reads `queues` on each trigger with no cache.
3. UNVERIFIED: the chat shows the `outside_hours` line as an assistant bubble (`speak_answer`). The default line's front door has tools, so the chat goes on; on the "Talk to a person" radio (`person_line`) it would end with "I am sorry, I cannot reach a colleague right now. Please call back later. Goodbye." instead.
4. UNVERIFIED: a chat transfer dialog live. Only the voice transfer is proven (`transfer-and-coach`); for a chat the Transfer button is enabled at once (`ActiveCall.tsx`).
5. UNVERIFIED: the narration fits the 20 s ring with real clip lengths. The spec checks it from `durations.json`.

## Demo data

Synapse Bank, its customers and its staff are fictional. A "Demo data" tag is on screen for the whole video. No customer ID, PIN, code or card number is typed, shown or spoken.

## What a take changes

| Change | Lasts | Reset |
|---|---|---|
| Queue hours of General and Specialists | Until the owner restores them | Restore step above |
| Two customer chats with model replies | Call records | None. Book the model calls in the demo spend ledger |
| One unstaffed escalation, one taken escalation and one wrap-up | For good | None needed |
| Presence of `demo-agent-1` | Until changed | The spec ends it Offline, also after a failure |

## Reproduce

From a worktree, point `DEMO_ROSTER` at the main repo's `secrets/demo-roster.md`. Owner steps first.

```sh
export DEMO_OUT=$HOME/synapse-run/demo-out
scripts/demo_narration.sh after-hours
cd e2e && DEMO_CONFIRM=1 DEMO_GENERAL_OPENS=HH:MM DEMO_ROSTER=$PWD/../secrets/demo-roster.md \
  perl -e 'alarm 1800; exec @ARGV' npx playwright test -c demo/playwright.config.mjs --headed demo/after-hours.spec.mjs
cd .. && node scripts/check_demo_gaps.mjs $DEMO_OUT/after-hours
node scripts/demo_narrated_mux.mjs $DEMO_OUT/after-hours demos/after-hours/after-hours-demo.mp4 \
  --seat customer=$DEMO_OUT/after-hours/customer.webm --seat agent=$DEMO_OUT/after-hours/agent.webm
python3 scripts/check_demo_assets.py
```

Then the restore step. There is no fixture dry run: the spec opens the live caller page. By hand: [GUIDE.md](GUIDE.md).

## Takes

| Run | Result |
|---|---|
| none | Not recorded yet (blocked on the owner step) |

## Source

Desk and chat selectors from `a-person-takes-over` and `transfer-and-coach` (recorded). Facts from `synapse/escalation/machine.py`, `synapse/escalation/hours.py`, `synapse/escalation/store.py`, `synapse/escalation/engine.py`, `synapse/workers/escalation_lines.py` and `synapse/console/web/src/features/desk/TransferDialog.tsx`.
