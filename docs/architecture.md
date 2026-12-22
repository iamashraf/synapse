# Architecture views

Four views of Synapse below the [README hero](../README.md#architecture). Each answers one question. Deep dives live in [tech/](tech/index.md).

## How to read the README diagram

Follow one call by the numbers on the arrows of [platform-architecture](diagrams/platform-architecture.html), the interactive version of the README diagram. Colors show the six concerns. A label ending in (off) is off in the base stack. Dashed lines write evidence. call-state is the control plane.

1. The caller speaks or types over LiveKit.
2. Guard in quotes the words as untrusted text.
3. The entry agent asks call-state for a handoff.
4. Call-state approves and passes a short note to a specialist agent.
5. The specialist asks for a tool action.
6. Policy runs it only if allowed. Connector and MCP tools pass an extra gate.
7. The specialist replies.
8. Guard out checks each sentence before the caller hears or reads it.

The six concerns, one color each:

- **Multi-agent orchestration:** the entry agent hands off to specialist agents, and call-state approves each handoff.
- **Guardrails:** untrusted text is quoted going in, and each sentence is checked going out.
- **Tools:** every tool action passes policy. Connector and MCP tools are built at runtime and are off in the base stack.
- **Safety:** policy, caps, staff, release gates and the trust base decide what may happen.
- **Observability:** one trace per call, an audit chain and a usage ledger. Metrics need `stack.sh otel`.
- **Explainability:** the call story and the explain view read the evidence back.

## Five questions it answers

**How do agents hand work to each other?** (orchestration)
The model asks, code decides. An agent can request a handoff, but call-state checks the target and the hop count first, and the next agent starts from a short note instead of the whole transcript. Every agent, flow and policy is a versioned record you publish, not code you redeploy.

**Who watches them?** (orchestration and observability)
Other agents. Four observers follow every live call (sentiment, guardrail, quality, supervisor) and a reviewer reads it afterwards. By default they only score. An operator can let them propose coach, flag or lock, always with evidence from that call. The demo setup enables coach and flag, and nothing enables lock.

**What are they allowed to do?** (guardrails, tools and safety)
Only what policy allows. Tool actions are denied unless a rule permits them, caller words reach the model as untrusted quotes, and every reply is checked before it's spoken.

**When does a person take over?** (safety)
Whenever it matters. Staff can listen in, coach, approve a pending action or take the call, and a model fault hands the call to a person instead of dropping it. Even the agent that builds agents can't publish its own work.

**How do you prove what happened?** (observability and explainability)
Every change goes draft, publish, gate, test, live, and a passing gate comes first. 23 red-team attacks are graded on what ended up in stored state, not on what the model said. Each call is one trace across every service, and the console retells it as a short story.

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
- **Knowledge:** asks a grounding provider on the host through `ground-relay`. An agent answers with a cited passage or refuses.

## One call

Question: who does what during one call, and where can it be stopped?

![One call: the caller's speech is quoted and masked, the entry agent asks call-state to hand off, the flow graph approves, the specialist agent runs tools through policy and searches knowledge, which asks the host grounding provider through ground-relay over mutual TLS, and each reply sentence is checked before it is spoken](diagrams/arch-call.svg)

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

![Trust boundaries: a mic-only token for the caller, password and TOTP for staff, call-state checks on tool actions, a default-deny egress proxy, cloud model calls on the egress network, and knowledge reaching the host grounding provider through ground-relay, where the provider holds the ground-provider identity](diagrams/arch-trust.svg)

Each arrow that crosses a boundary names its check or its data. The caller token is one room, and it grants the microphone only (`caller_jwt` in `synapse/callstate/app.py`). Cloud model calls leave on the `egress` network, not through the proxy. The proxy serves connector tools in the demo setup and relays local Ollama and Whisper. Knowledge reaches the grounding provider on the host through `ground-relay`, which only forwards: TLS runs end to end, and knowledge checks that the provider holds the `ground-provider` identity before it sends the bearer ([tech/ground-provider.md](tech/ground-provider.md)).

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
