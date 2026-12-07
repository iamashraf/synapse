# Synapse demos

Four demos of Synapse, an AI voice and chat contact centre for a sample bank, built on LangGraph and LiveKit. Open demos/index.html in a browser to see them (see [player/README.md](player/README.md)). None is recorded yet.

## Features

### A. Build

Agents, tools and typed state compiled into a graph: [Build a graph flow](build-a-graph-flow/GUIDE.md).

### B. Run

The agent runs the graph from chat to voice: [AI agent handles a call](ai-agent-handles-a-call/GUIDE.md).

### C. People

A person approves, takes over and supervises: [People in the loop](people-in-the-loop/GUIDE.md).

### D. Operate

One call followed by one id: [Explain and operate](explain-and-operate/GUIDE.md).

## Demos

Length is the narration alone, estimated. The recordings will be longer.

| Demo | Concept | Seats | Narration | Storyboard, status and blockers |
|---|---|---|---|---|
| Build a graph flow: [GUIDE](build-a-graph-flow/GUIDE.md) | Typed state, compile, publish, test | admin | about 3:27 | [README](build-a-graph-flow/README.md) |
| AI agent handles a call: [GUIDE](ai-agent-handles-a-call/GUIDE.md) | Graph agent on chat and LiveKit voice, observed | customer, observer, privacy | about 3:43 | [README](ai-agent-handles-a-call/README.md) |
| People in the loop: [GUIDE](people-in-the-loop/GUIDE.md) | Review, take-over, supervision | customer, approver, agents, supervisor | about 3:39 | [README](people-in-the-loop/README.md) |
| Explain and operate: [GUIDE](explain-and-operate/GUIDE.md) | Explain, trace, audit, cost | supervisor, Langfuse, operator | about 3:12 | [README](explain-and-operate/README.md) |

## Run order

1. `build-a-graph-flow` points "Lost or stolen card" at `demo_graph_flow` and writes `$DEMO_OUT/graph-demo-line.json`.
2. `ai-agent-handles-a-call` writes `$DEMO_OUT/graph-demo-calls.json`.
3. `people-in-the-loop` uses the same number.
4. `explain-and-operate` reads the calls file and costs $0. Run `scripts/backup.sh` before it.
5. Put the number back on the Lines page from `graph-demo-line.json`.
6. Reseed the callers whose cards were frozen: erase C2001 and C2006, then `DEMO_RESEED_CONFIRM=1 scripts/demo_reseed.sh all` ([details](reseed-demo-callers.md)).

An erase fences memory writes for 1 hour. Wait before another take.

Concept coverage (outside the repo): `~/notes/synapse/sdd/2026-12-06-typed-tool-registry/demo-coverage.md`

## Before you start

Bring up the demo stack and trust the local CA with [the tutorial](../docs/tutorial/README.md), pages 02 to 04.

### Addresses

| What | URL | Note |
|---|---|---|
| Customer page | http://help.localhost:8901/ | Chat or call |
| Console | http://127.0.0.1:8900/ | Staff. The tutorial's http://localhost:8900/ works in dev mode only |
| Caller simulator | http://127.0.0.1:8900/simulator | Places test calls |
| Langfuse | https://127.0.0.1:3000/ | Traces. Keep 127.0.0.1: the cookie is bound to it. https needs `STACK_MTLS=1`, else http |
| Call-state | https://127.0.0.1:8800/ | A 403 means it is up. https as for Langfuse |

Sources: `e2e/demo/lib.mjs`, `deploy/compose.demo.yaml`, `synapse/console/app.py`, tutorial 03.

### Logins and data

| What | File |
|---|---|
| Staff logins, one per role | `secrets/demo-roster.md` (`scripts/stack.sh seed`) |
| Demo callers C2001 to C2003 | `.secrets/demo/seed-callers.env` |
| Langfuse admin password | `.secrets/langfuse/admin_password` |

Only C2001 (Ana Demo) has a voiceprint, from a synthetic voice. Erasure needs the owner's superuser login.

### Reset before a take

The sample bank has no unfreeze. Do steps 5 and 6 of [Run order](#run-order) first.

## Recordings

Each recording will be `<folder>/<folder>-demo.mp4`, capped by `scripts/check_demo_assets.py`. Tools: [narration-kit.md](narration-kit.md) and [narration-voice.md](narration-voice.md).

## Honesty rules

- Fictional personas and sample data only: no credentials, one-time codes, tokens or real caller data.
- Masked values stay masked in recordings.
