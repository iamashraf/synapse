# Architecture views

Four views of Synapse below the [README hero](../README.md#architecture). Each answers one question. Deep dives live in [tech/](tech/index.md).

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

![One call: the caller's speech is quoted and masked, the entry agent asks call-state to hand off, the flow graph approves, the specialist agent runs tools through policy, and each reply sentence is checked before it is spoken](diagrams/arch-call.svg)

Follow the numbers. The model asks, call-state decides. Observers only score in the base stack. The demo setup lets them propose coach and flag. Nothing enables lock.

- Wire-level steps: [ref-call-path.md](ref-call-path.md)
- Deep dive: [tech/call.md](tech/call.md)

## Build and release

Question: who can change what an agent is, and what must pass before it is live?

![Build and release: a person or the assistant drafts, candidates pass the gates, only a person activates, and call-state verifies the signed bundle before it runs it](diagrams/arch-release.svg)

An AI can draft and propose. Only a person activates. `promote` and `regate` record eval results you supply. They do not run the evals.

The Builder assistant has caps: 8 tool calls a turn, 40 turns and 60,000 tokens a chat, 200,000 tokens a day per admin, 120 s wall time and a 60 s model timeout. The admin's typed text is the only instruction. Attachments and definitions reach the model as quotes. A Builder chat leaves a trace only with `stack.sh otel` on.

- Deep dives: [tech/design.md](tech/design.md), [tech/build.md](tech/build.md), [tech/release-signing.md](tech/release-signing.md)

## Trust boundaries

Question: what crosses which boundary, and what control sits there?

![Trust boundaries: a mic-only token for the caller, password and TOTP for staff, call-state checks on tool actions, a default-deny egress proxy, and cloud model calls on the egress network](diagrams/arch-trust.svg)

Each arrow that crosses a boundary names its check or its data. The caller token is one room, and it grants the microphone only (`caller_jwt` in `synapse/callstate/app.py`). Cloud model calls leave on the `egress` network, not through the proxy. The proxy serves connector tools in the demo setup and relays local Ollama and Whisper.

- Deep dive: [tech/security.md](tech/security.md)

## Where each signal goes

Question: where does each trace, metric, log and audit row end up?

![Signals: call spans go straight to Langfuse, Builder spans and metrics go through the collector, and audit rows and costs feed the call story and explain view](diagrams/arch-signals.svg)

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
