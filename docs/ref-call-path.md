# One call's path

This is the path of one voice call through the services. Over the default WebRTC stack and over QUIC mode only the browser to LiveKit leg differs ([ref-quic-mode.md](ref-quic-mode.md)).

```mermaid
sequenceDiagram
  participant B as Browser
  participant C as call-state
  participant L as LiveKit
  participant A as Agent worker
  participant M as LLM
  B->>C: POST /calls (pins flow and agent versions)
  C->>L: create_dispatch(agent)
  B->>L: join room (WebRTC, or MoQ over QUIC)
  L->>A: rtc_session
  A->>C: flow event
  C-->>A: next position (agent, fixed line)
  B->>A: speech, VAD, Whisper STT
  A->>M: guarded, quoted input
  M-->>A: reply or tool call
  A->>C: tool action (policy, tier, confirm)
  A->>B: sentence-checked reply, Kokoro TTS
  A->>C: masked transcript
  Note over A,C: handoff: model asks, call-state decides, next agent commits
  Note over C: after hang-up: memory extract, reviewer, usage, call story
```

Code: [`synapse/callstate/app.py`](../synapse/callstate/app.py), [`synapse/workers/agent.py`](../synapse/workers/agent.py), [`synapse/workers/handoff.py`](../synapse/workers/handoff.py).
