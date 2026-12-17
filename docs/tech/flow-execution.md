# Flow execution

A flow is a JSON or YAML document that lists steps and the events that move between them. This page explains how that document is loaded, checked and compiled, and how call-state runs it in one of two ways: the graph engine (LangGraph, the default) or the machine. It is an explanation page. For the symbols and lines only, see the [entry points](#entry-points). For one call end to end, see [ref-call-path.md](../ref-call-path.md).

## From document to a checked flow

The loader parses the text, refuses anything over 64 KiB or nested deeper than 6, then validates it against one strict schema (`synapse/flow/loader.py:135`, `synapse/flow/model.py:21-22`). Unknown keys and wrong types fail. Nothing is coerced.

The identity of a flow is `loader.sha256(doc)`, a hash of the canonical JSON with every default written out (`synapse/flow/loader.py:170-176`). Two documents with the same sha are the same flow. Every cache below uses it.

The gate then checks the document. `validate` runs structure and policy checks. Every document then gets a LangGraph compile check, in the worker's shape and in call-state's (`synapse/flow/gate.py:44-51`, `synapse/workers/flow_graph.py:261-270`).

![Flow gate: the loader checks size, depth and schema, then validate, compile_check in both graph shapes, the engine switch and the walk over every edge; a format error, any issue or an uncovered edge is refused, and a passing document is published with its sha256 as identity](../diagrams/flow-gate.svg)

Look for: a schema-2 document (typed `state`, `set`, `when` or a `call` step, see `graph_only` at `synapse/flow/model.py:178`) is refused when `FLOW_EXEC` is not `graph` (`synapse/flow/gate.py:54-59`). The walk is skipped when any other issue exists (`synapse/flow/gate.py:68-69`).

## The machine: one transition table

The machine is a set of pure functions over a frozen `Position` (`synapse/flow/machine.py:12-21`). Call-state, the simulator, both worker engines and the console all use it, so there is one rule for every move. The clock is passed in.

![Flow position states: the call starts at a step that waits for an event, apply either refuses and leaves the position unchanged or enters the next step, which waits again or ends the call; handoff_human or over_limit moves to an escalate step, and a hand back or cancel restores the saved step](../diagrams/flow-machine-states.svg)

Look for: a refusal never changes the position. `apply` raises `Refused` with one of four codes and returns a new `Position` otherwise (`synapse/flow/machine.py:24-25`, `:47-56`).

| Refusal | Raised when | Line |
|---|---|---|
| `unknown_step` | the position names a step the document lacks | `synapse/flow/machine.py:35` |
| `event_not_in_step` | the step's `on` table has no such event | `synapse/flow/machine.py:51` |
| `not_due` | `timeout` arrives before the deadline, less 0.5 s grace | `synapse/flow/machine.py:52-53` |
| `too_many_transitions` | 200 transitions already taken | `synapse/flow/machine.py:54-55` |

An escalate step is not terminal. Entering it saves the step it left (`synapse/callstate/staff_escalation.py:294`). When nobody is queued for or talking with the caller any more, a hand back or a cancel restores that step with a fresh window (`synapse/callstate/flowstate.py:109-118`, `synapse/callstate/app.py:1637-1653`). While a person has the call, the step's window waits.

An open offer of a person holds the step's timeout. A worker timeout then gets `409 offer_pending`, the worker says the offer again, and the next lapse queues a person (`synapse/callstate/flowstate.py:148-156`, `synapse/callstate/app.py:3883-3889`).

Rules that must hold (not model checked):
- Only an event in the step's `on` table moves the position.
- A refused move leaves the position and the transition count unchanged.
- The transition count only grows, so a loop ends at 200. A resume counts as one more transition.
- `due` returns `timeout` only for a step that has a `timeout` edge (`synapse/flow/machine.py:73-75`).

## Two ways to run a flow

`FLOW_EXEC` picks the engine in call-state. `graph` (the default) runs each move through a compiled LangGraph graph, still after the machine has checked the move (`synapse/callstate/flowstate.py:94-97`, `synapse/callstate/graphexec.py:323-327`). Empty or `machine` runs `machine.apply` alone. The engine is chosen when the call starts and stays for the life of the call (`synapse/callstate/app.py:2432-2433`).

| Setting | Default | Source | Effect |
|---|---|---|---|
| `FLOW_EXEC` | `graph` | `deploy/compose.yaml:178` | `graph` turns on the graph engine in call-state, console and studio; set and empty means the machine |
| `STORE_BACKEND` | `postgres` | `deploy/compose.yaml:177` | `postgres` is required by `FLOW_EXEC=graph` |
| `FLOW_ENGINE` | `langgraph` | `deploy/compose.yaml:430`, `synapse/workers/flow_engine.py:126` | the worker's engine, `direct` or `langgraph` |

Call-state refuses to start with `FLOW_EXEC=graph` on SQLite (`synapse/callstate/app.py:1326-1330`). The stack script reads both from `.env`. With neither line it picks Postgres and the graph engine. `STORE_BACKEND=sqlite` with no `FLOW_EXEC` line means the machine (`scripts/stack.sh:1079-1096`). A schema-2 document on the machine is refused at call start, not run with its state ignored (`synapse/callstate/graphhost.py:36-43`).

The default stack therefore runs the graph engine on Postgres. The worker then follows call-state's position and builds no graph of its own. It builds a LangGraph mirror per call only when call-state runs the machine and `FLOW_ENGINE` is `langgraph`.

## What the graph looks like

`compile_flow` turns each step into an `__enter` node (the effect) and, for a step that waits, a `__wait` node that only calls `interrupt()`. A resume therefore never repeats an effect (`synapse/workers/flow_graph.py:186-224`). Edges come from the step's `on` table through a router that raises `Refused` for an unknown event (`:124-134`, `:150-156`).

Call-state compiles the hosted shape: every step with edges waits, except a `call` step (`synapse/workers/flow_graph.py:172-175`). The worker compiles a different shape in which only agent, collect, confirm, review and required say steps wait (`:146-147`). The gate compiles both shapes (`:261-270`).

## One move on the graph engine

The worker reports an event to call-state. Call-state checks it against the machine, runs the graph for one move under its app lock and the open Postgres transaction, and writes the new position and checkpoint in that same transaction.

![Graph move sequence: the worker posts a flow event, call-state checks it with the machine, gets the shared compiled graph from GraphCache, binds a saver and resumes the graph with the event, the graph checkpoints to Postgres, and call-state commits the call row and delta rows in the same transaction before it answers with the new position](../diagrams/flow-graph-move.svg)

Look for: the graph and the call row commit together. A graph fault rolls the whole transaction back and hands the call to a person (`synapse/callstate/app.py:2177`, `:1606-1611`). The route is `synapse/callstate/app.py:3868-3905`.

Inside one move, `enter` rebuilds the graph thread from call-state's position if the two disagree, then dispatches the event (`synapse/callstate/graphexec.py:331-342`). Call-state's position is the truth. A `call` step starts a new thread, named `<call>/<n>`, for the target flow (`:271-298`, `:286`).

## Flow step: call-state moves, the worker follows

The worker never moves the position. It reports turns and events, and it realises the step call-state returns: the agent, its tools and the entry line.

![Follow sequence: the worker reads the pinned graph and the position, realises the step for the caller, reports turns and events to call-state, and takes the new position call-state returns; a 409 makes it read the position again, and a position in a tool reply moves it too, never backwards](../diagrams/flow-step-follow.svg)

Look for: a 409 says nothing to the caller. The worker reads the position again (`synapse/workers/flow_direct.py:177-179`, `:249-262`).

Call-state also moves the position itself: an action settles, a person is queued, or the clock runs out. The worker sees the new position in a tool reply or on its next read (`synapse/workers/flow_direct.py:218-231`). A position with a lower `seq` is ignored, so the worker never moves back.

## Where compiled graphs are cached

Compile takes about 1 ms for the repo's flows, measured once without a stack (about 6.5 ms at the 40-step cap, from an earlier report). The cache avoids it on every call, not because it is slow. Each layer has one key.

![Graph cache map: the flow document hashes to sha256, call-state's GraphCache keys on flow and sha256 and is warmed with published flows, a saver is bound per move and never cached, and the worker graph and the gate, console and studio checks compile without a shared cache](../diagrams/flow-graph-cache.svg)

Look for: the shared graph holds no saver and no per-call effect, so one compiled graph serves every call on that sha.

| Where | Key | Lifetime | Source |
|---|---|---|---|
| Call-state graph | `(flow, sha256)` | process, LRU 64 | `synapse/callstate/graphhost.py:86-138` |
| Warm-up | published active flows, and at boot pinned graph calls | at start and on each flow or studio reload | `synapse/callstate/app.py:1563-1574`, `:1521`, `:1543` |
| Parsed document | canonical JSON text | process, LRU 64 | `synapse/callstate/flowstate.py:50-56` |
| Saver binding | none | one move | `synapse/callstate/graphexec.py:44-46` |
| Worker graph | none | one call | `synapse/workers/flow_langgraph.py:71` |
| Console, studio, gate | none | none | `synapse/flow/gate.py:49-50` |

Why the design holds:
- The key is the content hash, so a republish is a new key and a rollback returns to an old one. No invalidation is needed. Calls in flight keep their pinned sha.
- `_compile` checks the document hashes to the key before it compiles. A hit checks that the document is the cached object or hashes to the key (`synapse/callstate/graphhost.py:61-63`, `:71-75`, `:103-105`).
- One thread compiles per key. Other keys do not wait. A failed compile is not cached, so each call on a broken document refuses again and goes to a person (`synapse/callstate/graphhost.py:108-138`).
- The effect reaches the node through the LangGraph run context, so no call's effect is stored in the shared graph (`synapse/callstate/graphhost.py:55-58`, `:46-52`).
- When call-state runs the graph, the worker follows call-state's position and builds nothing (`synapse/workers/flow_langgraph.py:64-66`). Otherwise it builds its own mirror and compares steps (`:67-71`).

## Not covered or unclear

- Warm-up runs at boot and on each reload. A call pinned to a version no longer served pays one cold compile.
- `structure_digest` (`synapse/workers/flow_graph.py:231-237`) is used by tests only. No cache is keyed by the LangGraph version.
- `graphexec.prune` has no caller. Checkpoint rows go only at retention, forget or delete (`synapse/callstate/graphexec.py:29-34`).
- Parsed `FlowDoc` objects are shared and not frozen. No writer exists today.

## Entry points

| Symbol | File:line | What it does |
|---|---|---|
| `load_text`, `load_file` | `synapse/flow/loader.py:135`, `:150` | parse and validate one document |
| `sha256`, `canonical` | `synapse/flow/loader.py:175`, `:170` | the flow's identity |
| `validate`, `required_events` | `synapse/flow/validate.py:422`, `:60` | structure, policy and call checks |
| `gate.check`, `check_runnable`, `run` | `synapse/flow/gate.py:44`, `:54`, `:62` | the publish checks |
| `graph_only` | `synapse/flow/model.py:178` | true for a schema-2 document |
| `start`, `apply`, `turn`, `due` | `synapse/flow/machine.py:43`, `:47`, `:64`, `:73` | the machine |
| `flowstate.new`, `enter`, `doc_of`, `resume` | `synapse/callstate/flowstate.py:29`, `:90`, `:55`, `:109` | the call's flow part |
| `engine_for` | `synapse/callstate/graphhost.py:36` | `graph` or `machine` per call |
| `GraphCache.get`, `warm_all` | `synapse/callstate/graphhost.py:100`, `:140` | the shared compiled graphs |
| `graphexec.start`, `enter` | `synapse/callstate/graphexec.py:301`, `:315` | first thread and one move |
| `compile_flow`, `compile_check` | `synapse/workers/flow_graph.py:178`, `:261` | document to LangGraph |
| `engine_name`, `make_engine` | `synapse/workers/flow_engine.py:124`, `:132` | the worker's engine |
