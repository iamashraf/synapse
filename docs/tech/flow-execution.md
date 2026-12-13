# Flow execution

A flow is a JSON or YAML document that lists steps and the events that move between them. This page explains how that document is loaded, checked and compiled, and how call-state runs it in one of two ways: the machine (default) or the graph engine (LangGraph). It is an explanation page. For the symbols and lines only, see the [entry points](#entry-points). For one call end to end, see [ref-call-path.md](../ref-call-path.md).

## From document to a checked flow

The loader parses the text, refuses anything over 64 KiB or nested deeper than 6, then validates it against one strict schema (`synapse/flow/loader.py:135`, `synapse/flow/model.py:21-22`). Unknown keys and wrong types fail. Nothing is coerced.

The identity of a flow is `loader.sha256(doc)`, a hash of the canonical JSON with every default written out (`synapse/flow/loader.py:170-176`). Two documents with the same sha are the same flow. Every cache below uses it.

The gate then checks the document. `validate` runs structure and policy checks. A schema-2 document (one with typed `state`, `set`, `when` or a `call` step, see `graph_only` at `synapse/flow/model.py:178`) also gets a LangGraph compile check (`synapse/flow/gate.py:44-52`).

```mermaid
flowchart LR
  T[document text] --> L[loader: size, depth, schema]
  L --> V[validate: structure, policy, calls]
  V --> G{graph_only?}
  G -- no --> C[simulate.walk: every edge]
  G -- yes --> K[compile_check with stub effects]
  K --> E{FLOW_EXEC is graph?}
  E -- no --> R[refuse: graph_engine_off]
  E -- yes --> C
  C --> P[publish: sha256 is the version identity]
```

Look for: only schema-2 documents reach `compile_check`, and they are refused when `FLOW_EXEC` is not `graph` (`synapse/flow/gate.py:55-60`). The walk is skipped when any other issue exists (`synapse/flow/gate.py:69-70`).

## The machine: one transition table

The machine is a set of pure functions over a frozen `Position` (`synapse/flow/machine.py:12-21`). Call-state, the simulator, both worker engines and the console all use it, so there is one rule for every move. The clock is passed in.

```mermaid
stateDiagram-v2
  [*] --> AtStep: start
  AtStep --> AtStep: turn (count, restart timeout)
  AtStep --> AtStep: turn over max_turns, caller applies max_turns
  AtStep --> NextStep: apply(event) taken from on table
  AtStep --> AtStep: Refused (position unchanged)
  NextStep --> AtStep: new deadline, turns 0
  AtStep --> [*]: end or escalate step
```

Look for: a refusal never changes the position. `apply` raises `Refused` with one of four codes and returns a new `Position` otherwise (`synapse/flow/machine.py:24-25`, `:47-56`).

| Refusal | Raised when | Line |
|---|---|---|
| `unknown_step` | the position names a step the document lacks | `synapse/flow/machine.py:35` |
| `event_not_in_step` | the step's `on` table has no such event | `synapse/flow/machine.py:51` |
| `not_due` | `timeout` arrives before the deadline, less 0.5 s grace | `synapse/flow/machine.py:52-53` |
| `too_many_transitions` | 200 transitions already taken | `synapse/flow/machine.py:54-55` |

Rules that must hold (not model checked):
- Only an event in the step's `on` table moves the position.
- A refused move leaves the position and the transition count unchanged.
- The transition count only grows, so a loop ends at 200.
- `due` returns `timeout` only for a step that has a `timeout` edge (`synapse/flow/machine.py:73-75`).

## Two ways to run a flow

`FLOW_EXEC` picks the engine in call-state. Empty or `machine` (the default) runs `machine.apply`. `graph` runs each move through a compiled LangGraph graph, still after the machine has checked the move (`synapse/callstate/flowstate.py:90-96`, `synapse/callstate/graphexec.py:322-327`). The engine is chosen when the call starts and stays for the life of the call (`synapse/callstate/app.py:2379-2380`).

| Setting | Default | Source | Effect |
|---|---|---|---|
| `FLOW_EXEC` | empty (the machine) | `deploy/compose.yaml:177` | `graph` turns on the graph engine in call-state, console and studio |
| `STORE_BACKEND` | `sqlite` | `deploy/compose.yaml:176` | `postgres` is required by `FLOW_EXEC=graph` |
| `FLOW_ENGINE` | `langgraph` | `deploy/compose.yaml:428`, `synapse/workers/flow_engine.py:126` | the worker's engine, `direct` or `langgraph` |

Call-state refuses to start with `FLOW_EXEC=graph` on SQLite (`synapse/callstate/app.py:1324-1328`). The stack script checks the same pair (`scripts/stack.sh:1079`). A schema-2 document on the machine is refused at call start, not run with its state ignored (`synapse/callstate/graphhost.py:32-39`).

The default public stack therefore runs the machine. The worker still builds a LangGraph mirror per call, because `FLOW_ENGINE` defaults to `langgraph`. Whether a deployment overrides these in its own `.env` is outside the repo.

## What the graph looks like

`compile_flow` turns each step into an `__enter` node (the effect) and, for a step that waits, a `__wait` node that only calls `interrupt()`. A resume therefore never repeats an effect (`synapse/workers/flow_graph.py:186-223`). Edges come from the step's `on` table through a router that raises `Refused` for an unknown event (`:150-156`).

Call-state compiles the hosted shape: every step with edges waits, except a `call` step (`synapse/workers/flow_graph.py:172-175`). The worker and the gate compile a different shape in which only agent, collect, confirm, review and required say steps wait (`:146-147`). See [not covered](#not-covered-or-unclear).

## One move on the graph engine

The worker reports an event to call-state. Call-state checks it against the machine, runs the graph for one move under its app lock and the open Postgres transaction, and writes the new position and checkpoint in that same transaction.

```mermaid
sequenceDiagram
  participant W as Worker
  participant C as call-state route
  participant M as machine
  participant H as GraphCache
  participant G as compiled graph
  participant P as Postgres
  W->>C: POST /calls/{id}/flow/event
  C->>C: stale position check (409)
  C->>M: flowstate.enter, machine.apply
  M-->>C: Refused, or ok
  C->>H: get(doc, sha256)
  H-->>C: shared graph, no saver
  C->>G: bind PostgresSaver, Command(resume=event)
  G->>P: checkpoint at exit
  G-->>C: node records, next waits
  C->>P: call row, call.delta rows, commit
  C-->>W: new position
```

Look for: the graph and the call row commit together. A graph fault rolls the whole transaction back and hands the call to a person (`synapse/callstate/app.py:2165`). The route is `synapse/callstate/app.py:3805-3835`.

Inside one move, `enter` rebuilds the graph thread from call-state's position if the two disagree, then dispatches the event (`synapse/callstate/graphexec.py:331-342`). Call-state's position is the truth. A `call` step starts a new thread, named `<call>/<n>`, for the target flow (`:271-298`, `:286`).

## Where compiled graphs are cached

Compile takes about 1 ms for the repo's flows, measured once without a stack (about 6.5 ms at the 40-step cap, from an earlier report). The cache avoids it on every call, not because it is slow. Each layer has one key.

```mermaid
flowchart TD
  D[flow document] -->|sha256| K{cache key}
  K --> CS[call-state GraphCache: LRU 64, in flight once per key]
  K --> WK[worker: one graph per call, InMemorySaver]
  K --> BT[build time: no cache, compile on every check]
  CS --> B[bind saver per move, never cached]
  WK --> X[freed at call end]
```

Look for: the shared graph holds no saver and no per-call effect, so one compiled graph serves every call on that sha.

| Where | Key | Lifetime | Source |
|---|---|---|---|
| Call-state graph | `(flow, sha256)` | process, LRU 64 | `synapse/callstate/graphhost.py:74-115` |
| Boot warm-up | published active flows and pinned graph calls | once, at start | `synapse/callstate/app.py:1557-1562` |
| Parsed document | canonical JSON text | process, LRU 64 | `synapse/callstate/flowstate.py:50-56` |
| Saver binding | none | one move | `synapse/callstate/graphexec.py:44-46` |
| Worker graph | none | one call | `synapse/workers/flow_langgraph.py:71` |
| Console, studio, gate | none | none | `synapse/flow/gate.py:50-51` |

Why the design holds:
- The key is the content hash, so a republish is a new key and a rollback returns to an old one. No invalidation is needed. Calls in flight keep their pinned sha.
- `_compile` checks the document hashes to the key before it compiles. A cache hit does not check again (`synapse/callstate/graphhost.py:58`, `:90-92`).
- One thread compiles per key. Other keys do not wait. A failed compile is not cached, so each call on a broken document refuses again and goes to a person (`synapse/callstate/graphhost.py:93-115`).
- The effect reaches the node through the LangGraph run context, so no call's effect is stored in the shared graph (`synapse/callstate/graphhost.py:51-54`, `synapse/callstate/graphhost.py:43-48`).
- When call-state runs the graph, the worker follows call-state's position and builds nothing (`synapse/workers/flow_langgraph.py:64-66`). Otherwise it builds its own mirror and compares steps (`:67-71`).

## Not covered or unclear

- The gate and the console compile the async, non-hosted shape. Call-state compiles `sync=True, hosted=True`, which adds a wait node to every step with edges. A document that fails only in the hosted shape would pass publish. All 23 files in `flows/` compile hosted today (one timed run). Source: `synapse/workers/flow_graph.py:261-268` against `synapse/callstate/graphhost.py:62`.
- Under `FLOW_EXEC=graph` a schema-1 document also runs on the graph, but the gate compiles only schema-2 documents (`synapse/flow/gate.py:49`).
- Warm-up runs at boot only. A flow published later pays one cold compile on its first call.
- `structure_digest` (`synapse/workers/flow_graph.py:231-237`) is used by tests only. No cache is keyed by the LangGraph version.
- `graphexec.prune` has no caller. Checkpoint rows go only at retention, forget or delete (`synapse/callstate/graphexec.py:29-34`).
- Parsed `FlowDoc` objects are shared and not frozen. No writer exists today.

## Entry points

| Symbol | File:line | What it does |
|---|---|---|
| `load_text`, `load_file` | `synapse/flow/loader.py:135`, `:150` | parse and validate one document |
| `sha256`, `canonical` | `synapse/flow/loader.py:175`, `:170` | the flow's identity |
| `validate`, `required_events` | `synapse/flow/validate.py:420`, `:58` | structure, policy and call checks |
| `gate.check`, `check_runnable`, `run` | `synapse/flow/gate.py:44`, `:55`, `:63` | the publish checks |
| `graph_only` | `synapse/flow/model.py:178` | true for a schema-2 document |
| `start`, `apply`, `turn`, `due` | `synapse/flow/machine.py:43`, `:47`, `:64`, `:73` | the machine |
| `flowstate.new`, `enter`, `doc_of` | `synapse/callstate/flowstate.py:29`, `:90`, `:55` | the call's flow part |
| `engine_for` | `synapse/callstate/graphhost.py:32` | `graph` or `machine` per call |
| `GraphCache.get`, `warm_all` | `synapse/callstate/graphhost.py:87`, `:117` | the shared compiled graphs |
| `graphexec.start`, `enter` | `synapse/callstate/graphexec.py:301`, `:315` | first thread and one move |
| `compile_flow`, `compile_check` | `synapse/workers/flow_graph.py:178`, `:261` | document to LangGraph |
| `engine_name`, `make_engine` | `synapse/workers/flow_engine.py:124`, `:132` | the worker's engine |
