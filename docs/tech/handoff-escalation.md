# Handoff and escalation

A call moves in two ways. A handoff passes the caller from one AI agent to another. An escalation passes the caller to a person on the desk. This page explains how each is decided and committed, and draws the escalation state machine from the code.

Mode: explanation. For the steps to try it by hand, see [3-human-in-the-loop.md](../3-human-in-the-loop.md). For the whole call, see [ref-call-path.md](../ref-call-path.md) and [call.md](call.md).

## Handoff: the model asks, call-state decides, the next agent commits

The model never moves the call. It calls the `transfer` tool (`synapse/workers/base.py:1032`). Call-state counts the hop and records a pending handoff. The next agent commits it by joining.

![Handoff sequence: the model calls transfer, Agent A checks locally and reads the call record, asks call-state for the handoff, which counts the hop and holds it pending, then Agent B joins and call-state makes it the active agent](../diagrams/handoff-request.svg)


*Look for: call-state answers twice, once to the request and once to the join. Only the join changes the active agent.*

### What each side checks

The worker refuses first, before call-state is asked (`synapse/workers/base.py:1050-1075`):

- The target is unknown, is this agent, or has no `handoff_<target>` edge in the current flow step.
- Another transfer or a human request already holds the turn (`_claim_turn`).
- The target's model provider is down.
- The caller has not verified enough for the target (`_verify_before`).

The worker also reads the call record first. If a required field is missing, the caller goes to a person instead (`synapse/workers/base.py:1076-1107`). The required fields are `intent`, `facts`, `done`, `pending` and `tier` (`synapse/workers/handoff.py:29`, `handoff_gaps` at `:32`).

Call-state then decides in `handoff` (`synapse/callstate/app.py:3351`). It refuses on the policy decision, on a handoff already pending, on a flow step with no such edge (`:3376`) and on the hop limit. At the hop limit it also raises an escalation with trigger `hop_limit` (`:3368`). The limit is `HANDOFF_HOP_LIMIT`, default 6 (`:1112`).

### What the request commits

- A request counts one hop and sets `pending_handoff` and `pending_at` (`synapse/callstate/app.py:3381-3382`). A repeat of the same target is the same request and counts no extra hop.
- A pending handoff that nobody joins lapses after `HANDOFF_TIMEOUT`, default 10 s. The hop stays counted (`:3318-3323`, `:1115`).
- The join clears `pending_handoff` and sets the active agent (`:3411-3413`). The flow position moves in the same step.

The worker waits for the old agent's speech to finish before it asks, up to 30 s, so the join window starts after the caller heard the goodbye (`synapse/workers/base.py:69`, `:1080`).

### What the next agent receives

`handoff_context` builds a short history: the last 6 spoken turns, with tool calls and instructions removed (`synapse/workers/handoff.py:66`). Lines said by another agent carry a `[<agent> team]` tag. `handoff_note` adds one system message with the reason, tier and code notes. The facts, done, pending and summary go in the caller data block of each request, each value quoted as data or withheld.

The new agent runs `_join` when it enters (`synapse/workers/base.py:853`, `:922`). If the commit is refused it asks once more, as the previous agent, before it gives up.

## Escalation: the state machine

An escalation is one row per call that tracks a request for a person. `synapse/escalation/machine.py` holds a pure function `step(state, event, row, ctx)` that returns a `Move` (new state plus effects) or a `Refusal("no_row")` (`synapse/escalation/machine.py:213`, `:223`). It reads no clock and does no I/O. The engine applies the effects (`synapse/escalation/engine.py:254`).

The states are in `synapse/escalation/model.py:28-29`. Open: `queued`, `offered`, `connecting`, `live`. Final: `unstaffed`, `returned`, `closed`. Row ids (R1 to R23) come from `TABLE` (`synapse/escalation/machine.py:136`).

![Escalation state machine: from no row a trigger opens queued, a take-over opens live, and nobody signed in or outside hours gives unstaffed; queued moves to offered, connecting and live, live returns to the AI or closes, and every open state closes when the call ends](../diagrams/handoff-escalation-states.svg)


*Look for: every open state can reach `closed` by R15, and the three final states have no outgoing edge. R15 on a final state keeps the state.*

Notes on the table that the diagram cannot show:

- A second trigger on an open row is R18. It keeps the state and may raise the priority to high (`synapse/escalation/machine.py:189`).
- R16 (a trigger on a `returned` row) is in `TABLE` and `step`, but the engine never reaches it. It looks up only open rows, so a trigger after a return opens a new row from no state (`synapse/escalation/engine.py:315-325`, `synapse/escalation/store.py:236`).
- R15 on a final state returns the same state with no effects (`synapse/escalation/machine.py:181-183`).
- R22 starts a hold window when the desk is open and nobody is signed in. The max-wait timer then ends in `unstaffed` (R23), not `returned` (R10). The `hold` flag on the row's snapshot selects it (`:162-165`, `:200`).
- R19 closes the old row. The new row for the other queue opens with R20 (`:173`).

### Timers

`_tick` runs the clock events (`synapse/escalation/engine.py:646`). It sends `RingExpired` when the offer ring ends, `ConnectTimeout` after `CONNECT_S` = 15 s (`synapse/escalation/machine.py:132`), `MaxWait` at the queue's limit, `MediaLost` after 20 s without the person's media (`synapse/escalation/engine.py:38`) and `ReassureDue` every 45 s while queued (`:37`). A tick that fails on one row rolls back that row only (`:628-644`).

### Rules that must hold (not model checked)

These are read from the code and its tests. No model checker has run on them.

1. At most one open escalation per call. The database enforces it with a unique index (`synapse/escalation/store.py:119`). `_trigger` also returns the open row's move first (`synapse/escalation/engine.py:315-317`).
2. At most one live offer per agent: unique index on `offered_to` (`synapse/escalation/store.py:120`).
3. Final states take no event except `CallEnded`, and R16 on `returned` (see above). Any other event has no row and the engine raises `EscalationRefused` (`synapse/escalation/machine.py:223`, `synapse/escalation/engine.py:281`).
4. `CallEnded` closes any open row, sets the call mode to active and moves the person to wrap-up (or back to ready if the offer was still ringing) (`synapse/escalation/machine.py:181-186`).
5. Every move runs under one engine lock and one store transaction (`synapse/escalation/engine.py:193-206`). An accept and a ring timeout on the same offer cannot both win: the loser finds the row in another state.
6. A failed token mint puts the offer back in the queue and keeps the agent ready (`:478-486`). A failed accept move revokes the token (`:487-494`).

## Offer, accept, live, return

![Offer sequence: the worker escalates and call-state queues the caller, the desk is offered the call and accepts, joins the LiveKit room, the worker reports the person's audio track so the row goes live, and a hand back returns the call to the AI](../diagrams/handoff-offer-accept.svg)


*Look for: the worker sees the person's audio track and tells call-state. The row goes live on that report, not on the accept.*

The worker raises an escalation through `POST /calls/{call_id}/escalate` (`synapse/callstate/staff_escalation.py:868`). The `request_human` tool, a guard flag, a hop limit, a context limit, a flow step or a model fault can each raise one (`synapse/workers/human.py:188`, `:178`, `:243`). The trigger names are in `synapse/escalation/model.py:9-14`. Call-state names a row `over_limit` when the caller says yes to an offer made for a tool result over its limit (see below).

Code speaks every line, not the model. `speak_answer` plays each directive and then switches the worker's mode (`synapse/workers/human.py:155`). A failed escalate call asks call-state whether the row exists anyway (`queued_now`, `:75`).

The person accepts at `/staff/escalations/{eid}/accept` (`synapse/callstate/staff_escalation.py:517`). The engine mints a LiveKit token first, then moves the row (`synapse/escalation/engine.py:475`). A chat call goes live at accept, because it has no audio track to wait for (`synapse/callstate/staff_escalation.py:528`). The chat page holds the person-joined frame until the worker posts its accepted line, for at most `JOIN_HOLD_S` = 5 s (`synapse/callstate/chat_routes.py:25`, `:86-92`).

The worker watches the room for the person's audio and reports `track_published` (`synapse/workers/agent.py:756-759`). Call-state then moves the row to `live` (`synapse/callstate/staff_escalation.py:677-678`). If the track vanishes for 20 s, R13 returns the call to the AI.

A hand back with a body saves the person's summary (done, todo, mood, identity checked) and the move in one transaction (`synapse/callstate/staff_escalation.py:612-621`). The worker's next record read carries it to the assistant (`synapse/callstate/app.py:3338`, `synapse/callstate/hitl.py:225`).

## Over-limit result: offer, the caller's yes or no, handover

A tool block can set a limit on a number in its result (`route_above`). A result over the limit fires the step's `over_limit` edge (`synapse/studio/blocks/tool.py:46-51`). The MCP server reports it to call-state as a tool event with outcome `over_limit` (`synapse/mcpserver/app.py:162`).

Call-state counts the event for the staff monitor. When the edge can reach an escalate step, call-state only records the offer of a person. The position does not move (`synapse/callstate/app.py:3776-3786`, `synapse/callstate/flowstate.py:121-133`). An edge to another agent's step is taken at once.

![Over-limit sequence: the MCP server reports over_limit and call-state records an offer, the worker withholds the value and says the offer of a person after the reply, then a yes queues a person on the over_limit edge, a no keeps the agent, and two silences queue a person](../diagrams/handoff-over-limit.svg)

*Look for: code says the offer, never the model. Only the caller's answer or two silences move the flow.*

The worker withholds the value from the model and sets `offer_due` (`synapse/workers/mcp_tools.py:307-309`). While the offer is due, `CodeSaysOffer` drops any question and any sentence that names a person or the team (`synapse/workers/output.py:85`). After the reply, `llm_node` says `HUMAN_OFFER` itself (`synapse/workers/base.py:515-519`). The worker reports the offer as heard, and the next caller turn answers it (`synapse/callstate/flowstate.py:178-179`, `:202-213`).

- Yes: the model calls `request_human`. Call-state stores the row with trigger `over_limit`, and the flow takes the `over_limit` edge (`synapse/callstate/staff_escalation.py:872-873`, `:283-302`).
- No, or anything else: the call stays with the agent. The step's timeout runs again.
- Silence: call-state holds the step's timeout. The first time it answers 409 `offer_pending`, and the worker says the offer again. The second time it answers `offer_lapsed`, and the worker queues a person with trigger `flow_step` (`synapse/callstate/app.py:3883-3889`, `synapse/workers/flow_direct.py:193-205`). Call-state counts that as consent and takes the `over_limit` edge too (`synapse/callstate/staff_escalation.py:273`).
- Nobody can be queued: the worker starts the fault handoff. The call is never ended here.

## Who gets the offer

![Routing flow: each tick takes queued rows with no offer, routing_mode picks the ranking, one eligibility filter keeps ready and reachable agents, and the row is offered or stays queued](../diagrams/handoff-who-gets-offer.svg)


*Look for: one filter for all three modes. The mode only changes how the survivors are ordered.*

Every mode takes calls in the same order: high priority first, then queue priority, then age (`synapse/escalation/router.py:21`, `:44`). `pick_offers` picks the agent idle longest (`:10`). `pick_routed` ranks by skill match, then fewer open calls, then idle time. Mode 2 adds a score from load, idle time and handle time (`:37`, `synapse/escalation/rules.py:28`, `scored.py`).

An agent is eligible only when `ready`, signed in within 75 s of the last heartbeat and with no desk page closed since (`synapse/escalation/presence.py:8`, `:25`, `:29`). A skilled agent wins until the call has waited `skill_fallback_s`. Then any ready agent can take it. With `any_queue` on, the fallback starts at once (`synapse/escalation/router.py:49`).

Hours are decided once, when the row opens. A closed queue gives R2. The router does not check them again (`synapse/escalation/router.py:17`, `synapse/escalation/engine.py:322`).

## Not covered, or unclear in the code

- `routing_mode` is read from a store setting in `_tick` (`synapse/escalation/engine.py:685`). This page did not trace who writes it.
- Observer coach and intervention paths are not covered here.
- Wrap-up, presence self-moves and `transfer_targets` are not drawn.
- R16 has no caller in the engine. Its tests were not read.
