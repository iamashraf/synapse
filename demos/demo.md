# Synapse demos

Two demos of Synapse, an AI voice and chat contact centre for a sample bank, built on LangGraph and LiveKit. Open demos/index.html in a browser to see them (see [player/README.md](player/README.md)). Neither is recorded yet.

## Features

### A. Builder

An admin finishes a call flow, publishes it and points a line at it: [Build it by voice](build-a-graph-flow/GUIDE.md).

### B. Calls at run time

A customer chats, then calls; a person approves and takes over; the call is explained: [Run and explain it](ai-agent-handles-a-call/GUIDE.md).

## Demos

Run them in this order: the second uses the flow the first publishes.

| Demo | Do it by hand | Storyboard, status and blockers |
|---|---|---|
| Build it by voice | [GUIDE](build-a-graph-flow/GUIDE.md) | [README](build-a-graph-flow/README.md) |
| Run and explain it | [GUIDE](ai-agent-handles-a-call/GUIDE.md) | [README](ai-agent-handles-a-call/README.md) |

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

The sample bank has no unfreeze, so reset before each take ([details](reseed-demo-callers.md)):

1. A superuser erases C2001 to C2003 on `/admin/privacy`.
2. Run `DEMO_RESEED_CONFIRM=1 scripts/demo_reseed.sh`.

## Recordings

Each recording will be `<folder>/<folder>-demo.mp4`, capped by `scripts/check_demo_assets.py`. Tools: [narration-kit.md](narration-kit.md) and [narration-voice.md](narration-voice.md).

## Honesty rules

- Fictional personas and sample data only: no credentials, one-time codes, tokens or real caller data.
- Masked values stay masked in recordings.
