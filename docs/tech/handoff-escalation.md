# Handoff and escalation

A call moves in two ways. A handoff passes the caller from one AI agent to another. An escalation passes the caller to a person on the desk. This page explains how each is decided and committed, and draws the escalation state machine from the code.

Mode: explanation. For the steps to try it by hand, see [3-human-in-the-loop.md](../3-human-in-the-loop.md). For the whole call, see [ref-call-path.md](../ref-call-path.md) and [call.md](call.md).

## Handoff: the model asks, call-state decides, the next agent commits

The model never moves the call. It calls the `transfer` tool (`synapse/workers/base.py:992`). Call-state counts the hop and records a pending handoff. The next agent commits it by joining.

```mermaid
sequenceDiagram
  participant A as Agent A (worker)
  participant C as call-state
  participant B as Agent B (worker)
  A->>A: transfer tool, local checks
  A->>C: GET record (handoff_gaps)
  A->>C: POST handoff (to, reason)
  C-->>A: allowed, or refused with a reason
  A->>B: resolve target, new agent with the note
  B->>C: POST joined (agent)
  C-->>B: record, active agent is now B
```

*Look for: call-state answers twice, once to the request and once to the join. Only the join changes the active agent.*

### What each side checks

The worker refuses first, before call-state is asked (`synapse/workers/base.py:1007-1034`):

- The target is unknown, is this agent, or has no `handoff_<target>` edge in the current flow step.
- Another transfer or a human request already holds the turn (`_claim_turn`).
- The target's model provider is down.
- The caller has not verified enough for the target (`_verify_before`).

The worker also reads the call record first. If a required field is missing, the caller goes to a person instead (`synapse/workers/base.py:1047-1065`). The required fields are `intent`, `facts`, `done`, `pending` and `tier` (`synapse/workers/handoff.py:29`, `handoff_gaps` at `:32`).

Call-state then decides in `handoff` (`synapse/callstate/app.py:3294`). It refuses on the policy decision, on a handoff already pending, on a flow step with no such edge (`:3319`) and on the hop limit. At the hop limit it also raises an escalation with trigger `hop_limit` (`:3311`). The limit is `HANDOFF_HOP_LIMIT`, default 6 (`:1110`).

### What the request commits

- A request counts one hop and sets `pending_handoff` and `pending_at` (`synapse/callstate/app.py:3324-3325`). A repeat of the same target is the same request and counts no extra hop.
- A pending handoff that nobody joins lapses after `HANDOFF_TIMEOUT`, default 10 s. The hop stays counted (`:3261`, `:1113`).
- The join clears `pending_handoff` and sets the active agent (`:3356`). The flow position moves in the same step.

The worker waits for the old agent's speech to finish before it asks, up to 30 s, so the join window starts after the caller heard the goodbye (`synapse/workers/base.py:69`, `:1040`).

### What the next agent receives

`handoff_context` builds a short history: the last 6 spoken turns, with tool calls and instructions removed (`synapse/workers/handoff.py:66`). Lines said by another agent carry a `[<agent> team]` tag. `handoff_note` adds one system message with the reason, tier and code notes. The facts, done, pending and summary go in the caller data block of each request, each value quoted as data or withheld.

The new agent runs `_join` when it enters (`synapse/workers/base.py:816`, `:927`). If the commit is refused it asks once more, as the previous agent, before it gives up.

## Escalation: the state machine

An escalation is one row per call that tracks a request for a person. `synapse/escalation/machine.py` holds a pure function `step(state, event, row, ctx)` that returns a `Move` (new state plus effects) or a `Refusal("no_row")` (`synapse/escalation/machine.py:213`, `:223`). It reads no clock and does no I/O. The engine applies the effects (`synapse/escalation/engine.py:253`).

The states are in `synapse/escalation/model.py:27-28`. Open: `queued`, `offered`, `connecting`, `live`. Final: `unstaffed`, `returned`, `closed`. Row ids (R1 to R23) come from `TABLE` (`synapse/escalation/machine.py:136`).

```mermaid
stateDiagram-v2
  [*] --> queued : R3 trigger, staff in hours
  [*] --> queued : R22 trigger, hold window
  [*] --> queued : R20 transfer in
  [*] --> live : R21 take over from AI
  [*] --> unstaffed : R1 nobody signed in
  [*] --> unstaffed : R2 outside hours
  queued --> offered : R4 offer
  queued --> returned : R10 max wait
  queued --> unstaffed : R23 max wait after hold
  queued --> returned : R11 cancel
  queued --> queued : R17 reassure
  offered --> queued : R5 decline
  offered --> queued : R6 ring expired
  offered --> connecting : R7 accept
  connecting --> live : R8 track seen
  connecting --> queued : R9 connect timeout
  live --> returned : R12 hand back
  live --> returned : R13 media lost
  live --> live : R14 take over
  live --> closed : R19 transfer out
  queued --> closed : R15 call ended
  offered --> closed : R15 call ended
  connecting --> closed : R15 call ended
  live --> closed : R15 call ended
```

*Look for: every open state can reach `closed` by R15, and the three final states have no outgoing edge. R15 on a final state keeps the state.*

Notes on the table that the diagram cannot show:

- A second trigger on an open row is R18. It keeps the state and may raise the priority to high (`synapse/escalation/machine.py:189`).
- R16 (a trigger on a `returned` row) is in `TABLE` and `step`, but the engine never reaches it. It looks up only open rows, so a trigger after a return opens a new row from no state (`synapse/escalation/engine.py:311-324`, `synapse/escalation/store.py:236`).
- R15 on a final state returns the same state with no effects (`synapse/escalation/machine.py:181-183`).
- R22 starts a hold window when the desk is open and nobody is signed in. The max-wait timer then ends in `unstaffed` (R23), not `returned` (R10). The `hold` flag on the row's snapshot selects it (`:162-165`, `:200`).
- R19 closes the old row. The new row for the other queue opens with R20 (`:173`).

### Timers

`_tick` runs the clock events (`synapse/escalation/engine.py:639`). It sends `RingExpired` when the offer ring ends, `ConnectTimeout` after `CONNECT_S` = 15 s (`synapse/escalation/machine.py:132`), `MaxWait` at the queue's limit, `MediaLost` after 20 s without the person's media (`synapse/escalation/engine.py:37`) and `ReassureDue` every 45 s while queued (`:36`). A tick that fails on one row rolls back that row only (`:621`).

### Rules that must hold (not model checked)

These are read from the code and its tests. No model checker has run on them.

1. At most one open escalation per call. The database enforces it with a unique index (`synapse/escalation/store.py:119`). `_trigger` also returns the open row's move first (`synapse/escalation/engine.py:314-316`).
2. At most one live offer per agent: unique index on `offered_to` (`synapse/escalation/store.py:120`).
3. Final states take no event except `CallEnded`. Any other event has no row and the engine raises `EscalationRefused` (`synapse/escalation/machine.py:223`, `synapse/escalation/engine.py:279`).
4. `CallEnded` closes any open row, sets the call mode to active and moves the person to wrap-up (or back to ready if the offer was still ringing) (`synapse/escalation/machine.py:181-186`).
5. Every move runs under one engine lock and one store transaction (`synapse/escalation/engine.py:192-203`). An accept and a ring timeout on the same offer cannot both win: the loser finds the row in another state.
6. A failed token mint puts the offer back in the queue and keeps the agent ready (`:468-479`). A failed accept move revokes the token (`:480-487`).

## Offer, accept, live, return

```mermaid
sequenceDiagram
  participant W as Worker
  participant E as Engine (call-state)
  participant D as Desk (person)
  participant L as LiveKit room
  W->>E: POST escalate (trigger, reason)
  E-->>W: queued, directive lines, mode waiting
  E->>D: offer (tick, pick agent)
  D->>E: accept
  E-->>D: room token, state connecting
  D->>L: join room, publish audio
  W->>E: staff media track_published
  E-->>W: live, mode passive
  D->>E: hand back with summary
  E-->>W: back to AI, mode active
```

*Look for: the worker sees the person's audio track and tells call-state. The row goes live on that report, not on the accept.*

The worker raises an escalation through `POST /calls/{call_id}/escalate` (`synapse/callstate/staff_escalation.py:848`). The `request_human` tool, a guard flag, a hop limit, a context limit or a model fault can each raise one (`synapse/workers/human.py:187`, `:177`, `:242`).

Code speaks every line, not the model. `speak_answer` plays each directive and then switches the worker's mode (`synapse/workers/human.py:154`). A failed escalate call asks call-state whether the row exists anyway (`queued_now`, `:74`).

The person accepts at `/staff/escalations/{eid}/accept` (`synapse/callstate/staff_escalation.py:497`). The engine mints a LiveKit token first, then moves the row (`synapse/escalation/engine.py:468`). A chat call goes live at accept, because it has no audio track to wait for (`synapse/callstate/staff_escalation.py:508`).

The worker watches the room for the person's audio and reports `track_published` (`synapse/workers/agent.py:756-759`). Call-state then moves the row to `live` (`synapse/callstate/staff_escalation.py:658`). If the track vanishes for 20 s, R13 returns the call to the AI.

A hand back with a body saves the person's summary (done, todo, mood, identity checked) and the move in one transaction (`synapse/callstate/staff_escalation.py:584-600`). The worker's next record read carries it to the assistant (`synapse/callstate/app.py:3282`, `synapse/callstate/hitl.py:225`).

## Who gets the offer

```mermaid
flowchart TD
  T[tick: queued rows with no offer] --> M{routing_mode}
  M -- 0 --> P1[pick_offers: idle longest]
  M -- 1 --> P2[pick_routed: rules]
  M -- 2 --> P3[pick_routed: rules then scored]
  P1 --> F{ready, reachable,<br/>not declined, skill or waited}
  P2 --> F
  P3 --> F
  F -- none --> W[stay queued]
  F -- found --> O[Offer move R4]
```

*Look for: one filter for all three modes. The mode only changes how the survivors are ordered.*

Every mode takes calls in the same order: high priority first, then queue priority, then age (`synapse/escalation/router.py:21`, `:44`). `pick_offers` picks the agent idle longest (`:10`). `pick_routed` ranks by skill match, then fewer open calls, then idle time. Mode 2 adds a score from load, idle time and handle time (`:37`, `synapse/escalation/rules.py:28`, `scored.py`).

An agent is eligible only when `ready`, signed in within 75 s of the last heartbeat and with no desk page closed since (`synapse/escalation/presence.py:8`, `:25`, `:29`). A skilled agent wins until the call has waited `skill_fallback_s`. Then any ready agent can take it. With `any_queue` on, the fallback starts at once (`synapse/escalation/router.py:49`).

Hours are decided once, when the row opens. A closed queue gives R2. The router does not check them again (`synapse/escalation/router.py:17`, `synapse/escalation/engine.py:321`).

## Not covered, or unclear in the code

- `routing_mode` is read from a store setting in `_tick` (`synapse/escalation/engine.py:678`). This page did not trace who writes it.
- Observer coach and intervention paths are not covered here.
- Wrap-up, presence self-moves and `transfer_targets` are not drawn.
- R16 has no caller in the engine. Its tests were not read.
