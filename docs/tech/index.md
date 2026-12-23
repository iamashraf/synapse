# Technical pages: map

Reference. These pages explain how Synapse works inside: the design and build paths, one call, flows, observers, release signing, tracing, startup and security. Each page has diagrams read from the code, with `path:line` cites. The task docs in [docs/](../README.md) tell you what to do. These pages tell you why it works that way.

## Pages

| Page | Mode | What it answers | Main code |
|---|---|---|---|
| [design.md](design.md) | explanation | How does a studio draft become a live version? Diagram: [version-lifecycle.html](../diagrams/version-lifecycle.html) draws the four states and three moves of `ALLOWED`. Gate, test and canary appear as marks on a candidate. | `synapse/studio/lifecycle.py`, `synapse/studio/ops.py` |
| [build.md](build.md) | explanation | How do the builder assistant, prompt releases and the improvement loop change an agent? | `synapse/studio/assistant/`, `synapse/prompts/states.py`, `synapse/loop/` |
| [call.md](call.md) | explanation | What happens in one call, step by step? | `synapse/workers/agent.py`, `synapse/callstate/app.py` |
| [handoff-escalation.md](handoff-escalation.md) | explanation | How does a call pass to another agent or a person? | `synapse/escalation/`, `synapse/workers/handoff.py` |
| [flow-execution.md](flow-execution.md) | explanation | How is a flow checked, compiled and run? | `synapse/flow/`, `synapse/callstate/graphhost.py` |
| [observers-interventions.md](observers-interventions.md) | explanation | Who may coach, lock or flag a call, and why never end it? | `synapse/control/`, `synapse/callstate/hitl.py` |
| [release-signing.md](release-signing.md) | explanation | How does a live version reach call-state, and how does the kill switch hold? | `synapse/studio/bundle.py` |
| [tracing.md](tracing.md) | explanation | How does a call become a trace, and what is masked? | `synapse/tracing.py`, `synapse/otel.py` |
| [startup-seeding.md](startup-seeding.md) | explanation | What does `stack.sh` do, and how does seeding run? | `scripts/stack.sh`, `synapse/seeding/` |
| [ground-provider.md](ground-provider.md) | explanation | How does the knowledge service use an outside grounding provider, how does it send approved documents there, and what happens when it fails? | `synapse/knowledge/ground/` |
| [ground-contract-rev8-purge-proposal.md](ground-contract-rev8-purge-proposal.md) | reference | What does a provider need to build so the host can purge a withdrawn document, and prove it? | `synapse/knowledge/sync/purge.py`, `synapse/knowledge/ground/purge_client.py` |
| [security.md](security.md) | explanation | How do mTLS identities and the egress proxy work? | `synapse/pki/`, `synapse/tls/`, `synapse/egress/` |
| [statecharts.md](statecharts.md) | reference | What are the states, events and rules of each state machine? | see the page |

## Start here

1. [call.md](call.md), with [ref-call-path.md](../ref-call-path.md) open beside it.
2. [design.md](design.md), then [release-signing.md](release-signing.md).
3. [handoff-escalation.md](handoff-escalation.md) and [observers-interventions.md](observers-interventions.md).
4. [flow-execution.md](flow-execution.md) and [build.md](build.md).
5. [security.md](security.md), [tracing.md](tracing.md), [startup-seeding.md](startup-seeding.md).
6. [statecharts.md](statecharts.md) when you review a state rule.

## Other diagrams

- [ref-call-path.md](../ref-call-path.md): one call through the services.
- [architecture.md](../architecture.md): the system by concern, one call, build and release, trust boundaries and signals.
- [docs/diagrams/](../diagrams/): version lifecycle, as HTML and SVG.

## Not covered or unclear in the code

Each page ends with its own list. These items cross pages.

- R16 in the escalation `TABLE` is unreachable. The engine looks up open rows only.
- `optimise` in `synapse/evals/gepa.py` is called only by that file's own CLI.
- `graphexec.prune` has no caller.
- No state column exists per intervention. Only the `hitl_interventions` row is stored.
- No state machine is model checked. TLA+ specs for escalation and for intervention with handoff are the next step.
