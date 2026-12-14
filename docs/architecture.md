# Architecture views

Four views of Synapse below the [README hero](../README.md#architecture). Each answers one question. Deep dives live in [tech/](tech/index.md).

Key for all diagrams: a blue border calls a model, a dashed border is off in the base stack, dotted lines write evidence.

## Names used on this page

- **call-state:** the orchestrator. It runs the LangGraph flow and approves each handoff.
- **Entry agent:** verifies the caller and routes.
- **Specialist agents:** one job each, defined as studio data.
- **Observer agents:** sentiment, guardrail, quality and supervisor live, a reviewer after the call.
- **Builder assistant:** drafts agents by chat. It has no activate tool.
- **Guard in, guard out:** quote and mask what a model reads, check each sentence before it is spoken.
- **Policy:** default deny, then tier, then confirm.
- **Staff console:** where people approve, coach, listen and take over.
- **Signed bundle:** the live versions, signed. call-state runs only what verifies.

## One call

Question: who does what during one call, and where can it be stopped?

```mermaid
flowchart LR
  Caller(["Caller"])
  Staff(["Staff at the console"])
  subgraph W["Agent worker: one LiveKit session"]
    Gin["Guard in: quote and mask"]
    Data["Caller data: one quoted user block"]
    Entry["Entry agent: verify, route"]
    Spec["Specialist agent: one job"]
    Gout["Guard out: check each sentence"]
  end
  subgraph C["call-state"]
    Flow["Flow graph on LangGraph: position, handoffs, hop limit 6"]
    Policy["Policy: default deny, tier, confirm"]
  end
  Obs["Observer agents: score each turn"]
  Models["Model per role: Claude or Ollama"]
  Know["Memory and knowledge"]
  Tools["Tools"]
  Trace[("One trace and audit chain per call")]
  Caller -->|"1 speech to text"| Gin
  Gin -->|"2 untrusted quote"| Entry
  Entry -->|"3 asks to hand off"| Flow
  Flow -->|"4 approves, passes a short note"| Spec
  Spec -->|"5 tool action"| Policy
  Policy -->|"6 only if allowed"| Tools
  Spec -->|"7 reply"| Gout
  Gout -->|"8 speech"| Caller
  Know -->|"recall, card rows"| Data
  Data -->|"after the newest message"| Spec
  Entry & Spec -->|"model call"| Models
  Spec -->|"recall, cited search"| Know
  Obs -->|"proposes coach, flag or lock only if enabled"| Flow
  Flow -->|"escalation or model fault"| Staff
  Staff -->|"approve, take over"| Flow
  Spec & Flow & Obs -.->|"spans, audit rows"| Trace
  classDef model stroke:#0969da,stroke-width:2px
  class Entry,Spec,Obs model
```

Follow the numbers. The model asks, call-state decides. Observers only score in the base stack. The demo setup lets them propose coach and flag. Nothing enables lock.

- Wire-level steps: [ref-call-path.md](ref-call-path.md)
- Deep dive: [tech/call.md](tech/call.md)

## Build and release

Question: who can change what an agent is, and what must pass before it is live?

```mermaid
flowchart LR
  Builder(["Builder: staff"])
  Asst["Builder assistant: drafts by chat, no activate tool"]
  Loop["Improvement loop: proposes prompts, stops at candidate"]
  subgraph S["Studio"]
    Draft["Draft: editable"]
    Cand["Candidate: hashed version"]
    Active["Active"]
    Rej["Rejected"]
    Ret["Retired"]
  end
  Gate["Gates: evals 3 of 3, red team 23 attacks"]
  Bundle["Signed bundle"]
  CS["call-state: verifies the bundle, then runs it"]
  Builder -->|"asks"| Asst
  Asst -->|"drafts only"| Draft
  Builder -->|"edits by hand"| Draft
  Draft -->|"submit"| Cand
  Loop -->|"propose"| Cand
  Cand -->|"gate, test, canary"| Gate
  Gate -->|"marks recorded"| Cand
  Cand -->|"activate, by a person"| Active
  Cand -->|"reject"| Rej
  Active -->|"supersede, retire"| Ret
  Active -->|"publish"| Bundle
  Bundle -->|"verify"| CS
  classDef model stroke:#0969da,stroke-width:2px
  class Asst,Loop model
```

An AI can draft and propose. Only a person activates. `promote` and `regate` record eval results you supply. They do not run the evals.

The Builder assistant has caps: 8 tool calls a turn, 40 turns and 60,000 tokens a chat, 200,000 tokens a day per admin, 120 s wall time and a 60 s model timeout. The admin's typed text is the only instruction. Attachments and definitions reach the model as quotes. A Builder chat leaves a trace only with `stack.sh otel` on.

- Deep dives: [tech/design.md](tech/design.md), [tech/build.md](tech/build.md), [tech/release-signing.md](tech/release-signing.md)

## Trust boundaries

Question: what crosses which boundary, and what control sits there?

```mermaid
flowchart TB
  subgraph U["Untrusted"]
    Caller(["Caller browser"])
    Apps["External apps and MCP servers"]
  end
  subgraph ST["Staff"]
    StaffB(["Staff browser"])
    Console["Console gateway: roles, step-up"]
  end
  subgraph M["Services: mTLS with STACK_MTLS=1, one identity each"]
    LK["LiveKit"]
    Agent["Agent worker with guard"]
    CS["call-state with policy"]
    MCP["MCP server"]
    Obs["Observer"]
    Stores["Memory, knowledge"]
    Studio["Studio, Builder assistant"]
  end
  Proxy["Egress proxy: allow-list, default deny"]
  Cloud["Claude: cloud models"]
  Local["Ollama: local models"]
  Caller -->|"token for one room, microphone only"| LK
  LK -->|"caller words become untrusted quotes"| Agent
  StaffB -->|"password and TOTP"| Console
  Console -->|"role check per route"| CS
  Agent -->|"tool action: default deny"| CS
  Agent -->|"MCP read: call-state checks first"| MCP
  Agent -->|"MCP write: waits for the caller's yes"| CS
  MCP -->|"listed hosts only"| Proxy
  Proxy -->|"connector and MCP traffic"| Apps
  Proxy -->|"local model relay"| Local
  Agent -->|"per caller, erasable"| Stores
  Studio -->|"signed bundle"| CS
  Obs -->|"propose only, with evidence"| CS
  Agent & Obs & Studio -->|"egress network, no proxy"| Cloud
  classDef off stroke-dasharray:5 5
  class MCP,Proxy,Local off
```

Every arrow that crosses a box edge names its check. The caller token is one room, and it grants the microphone only (`caller_jwt` in `synapse/callstate/app.py`). Cloud model calls leave on the `egress` network, not through the proxy. The proxy serves connector tools in the demo setup and relays local Ollama and Whisper.

- Deep dive: [tech/security.md](tech/security.md)

## Where each signal goes

Question: where does each trace, metric, log and audit row end up?

```mermaid
flowchart LR
  Calls["Calls: agent worker, call-state, observers"]
  Asst["Builder assistant"]
  Svc["Every service"]
  Trace[("Langfuse")]
  Col["OTel collector"]
  Prom["Prometheus"]
  Graf["Grafana: 6 dashboards"]
  Audit[("Audit chain and usage ledger")]
  Story["Call story"]
  Explain["Explain view"]
  Calls -.->|"call spans, OTLP"| Trace
  Asst -.->|"Builder chat spans, port 4319, bearer token"| Col
  Col -.->|"forwards only those spans"| Trace
  Svc -.->|"metrics and logs, port 4318"| Col
  Col -->|"scrape"| Prom
  Prom --> Graf
  Graf -.->|"exemplar link opens the trace"| Trace
  Calls -.->|"audit rows, tokens, cost"| Audit
  Audit -->|"checks, tool calls, decisions"| Story
  Audit -->|"tool outcomes, cost by role"| Explain
  classDef off stroke-dasharray:5 5
  class Col,Prom,Graf off
```

Call spans skip the collector. Only `stack.sh otel` starts the collector, Prometheus and Grafana. Explain reads call detail, decision rows, the worker's audit trail and the cost ledger. It does not read Langfuse.

### What you can see afterwards

| Step | Langfuse trace | Audit chain | Usage ledger | Call story and explain view |
|---|---|---|---|---|
| Caller turn and reply | span, masked | | tokens, cost | turn, timing |
| Handoff | span | row | | why this agent |
| Tool action | span | row | | allowed or denied, and why |
| Observer verdict | span | row | tokens, cost | coverage, and any coach, flag or lock |
| Staff intervention | | row | | who, what, when |
| Version release | | row | | version pinned on the call |

- Deep dives: [tech/tracing.md](tech/tracing.md), [ops/observability.md](ops/observability.md)

## Off by default

- **Metrics:** `STACK_OTEL=1 scripts/stack.sh otel`.
- **MCP tools:** `STACK_MCP=1`, which needs `STACK_MTLS=1`.
- **Connector tools:** demo setup, and only when the owner's connector file exists.
- **mTLS:** `STACK_MTLS=1`.
- **Observer interventions:** the base stack scores only.
- **Builder assistant:** the `studio-assistant` profile, started with `scripts/stack.sh studio`.
- **Missing:** no SSO and no second approver.
