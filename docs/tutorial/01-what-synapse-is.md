# 1. What Synapse is

Synapse is a platform for AI agents that take calls and chats. It runs on LangGraph (agent flows) and LiveKit (real-time audio). Banking is only the sample domain.

Speech runs on your Mac: Whisper for speech to text, Kokoro for text to speech. Claude is reached through the `ant` login profile. Langfuse records a trace of every call.

## The parts

| Part | Job |
|---|---|
| Caller page | The customer's web page for chat and "Call us" |
| LiveKit | Carries the call audio |
| Agent workers | Listen, think and speak; hand over to specialist agents |
| Call-state | The service that owns each call: policy, verification, tool gates, the audit chain |
| Console | Staff web app: agent desk, supervisor wall, admin settings, Flow Studio |
| Langfuse | Trace store and viewer |

## One call, end to end

```mermaid
flowchart LR
  C[Caller page] -->|audio, chat| L[LiveKit]
  L --> A[Agent worker]
  A <-->|every tool call checked| S[Call-state]
  S --> U[Audit chain]
  S --> K[Console]
  A -->|trace| F[Langfuse]
```

The agent never acts on its own. Call-state decides whether a tool may run for this caller, and writes an audit row for it.

## Where to go next

- Run it: [2. Prerequisites and first run](02-prerequisites-and-first-run.md)
- What works today: the [checklist](README.md#checklist)

Verified: rows 1 to 5.
