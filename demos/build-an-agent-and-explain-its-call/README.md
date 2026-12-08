# Build an agent, call it, explain the call

An admin builds a tool and a specialist agent as data, releases them through a gate, and then explains a real voice call that used them.

## Seats

| Seat | Who | Where |
|---|---|---|
| Staff | `demo-admin-sup`, builds and explains | Console |
| Caller | Synthetic voice (Kokoro `am_echo`) | Help page |

The bank is only the setting. Speech runs locally and LiveKit carries the call. LangGraph runs the flow.

## Chapters

| Time | Chapter |
|---|---|
| 0:05 | Build a tool |
| 0:51 | Build a specialist |
| 1:33 | Describe the flow |
| 2:03 | Put it on a number |
| 2:26 | Call the number |
| 2:53 | Explain the call |

## What to know

- Waits for the model eval and the builder chat are cut out of the video.
- The flow and line releases play without a line for each click.
- The build part and the call part were recorded in two runs on the same objects.
- Record with the steps in [GUIDE.md](GUIDE.md). The spec is `e2e/demo/build-an-agent-and-explain-its-call.spec.mjs`.
