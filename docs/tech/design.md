# Design: from studio draft to live

Type: explanation. Twin page: [build.md](build.md), which covers the builder assistant and prompt releases.

A studio block (agent, tool, flow, policy, guardrail, template, sensitivity, binding) is data. Staff edit a draft, the studio freezes it as a hashed version, a gate checks it, and only then can it serve calls. This page explains each step and why it exists. For the click path see [3-build-by-hand.md](../3-build-by-hand.md); for the state picture see [version-lifecycle](../diagrams/version-lifecycle.html).

## One version, four states

A version has exactly four states: `candidate`, `active`, `rejected` and `retired`. The table `ALLOWED` lists the only legal moves (`synapse/studio/lifecycle.py:11`), and `_move` refuses any other (`synapse/studio/ops.py:285`).

```mermaid
stateDiagram-v2
    [*] --> candidate: submit, propose, rollback
    candidate --> candidate: gate, approve, promote_test, promote_canary
    candidate --> active: activate
    candidate --> rejected: reject
    active --> retired: supersede, retire
    active --> active: disable, regate
    rejected --> [*]
    retired --> [*]
```

*Look for: gate, test and canary are not states. They are marks on a candidate, recorded as candidate-to-candidate rows.*

The [version-lifecycle diagram](../diagrams/version-lifecycle.html) draws the four states and three moves above. Gate, test and canary are not states, so it shows them as marks on a candidate: a gate report, a test pointer and a canary split.
### Rules that must hold

Not model checked. Each rule is read from the code, not proved.

- A version moves only along the three pairs in `ALLOWED` (`synapse/studio/lifecycle.py:11`).
- `activate` retires the current active version and activates the candidate in one call (`synapse/studio/ops.py:905`, `:906`). The code does this inside one handler. This page did not check whether the store also enforces one active version per name.
- `activate` needs a passed gate for the same sha, with the active set unchanged since (`synapse/studio/ops.py:262`).
- `activate` needs the candidate to be the one in test (`synapse/studio/ops.py:919`).
- A rollback never restores an old version in place. It makes a new candidate from the old body (`synapse/studio/ops.py:1025`).
- Every state change bumps `desired_seq`, which call-state reads to refresh its bundle (`synapse/studio/ops.py:871`).

## Draft, validate, submit

A draft is mutable and has a revision number. The save route needs `If-Match` on that revision, so two editors cannot overwrite each other (`synapse/studio/api/lifecycle.py:342`). `draft/test` runs the validator on the draft and, for a flow, the walk (`synapse/studio/api/lifecycle.py:395`). It changes nothing but the stored validation result.

`submit` is the first real step. It rechecks the revision, refuses a second candidate with the same body, validates again, and writes a candidate with its sha256 (`synapse/studio/ops.py:292`, `:322`). Validation fails closed: no validator means no candidate (`synapse/studio/ops.py:329`).

Here "test" means two things. `draft/test` is a dry check of a draft. `promote_test` points the test environment at a candidate. This page uses "promote to test" for the second.

## Gate, test, live

The gate is code only. It recomputes every check against the active set of that moment, then binds the report to the sha and to the hashes of the catalogue, floor and packs (`synapse/studio/ops.py:453`). A later change to any of those makes the report stale, and `_gate` refuses it (`synapse/studio/ops.py:255`).

```mermaid
sequenceDiagram
    participant C as Console
    participant A as Studio API
    participant S as Studio ops
    participant W as Eval worker
    C->>A: POST publish (If-Match rev)
    A->>S: submit
    S-->>C: candidate vNNN, sha256
    C->>A: POST versions/vNNN/gate
    A->>S: run_gate
    S-->>S: checks, report bound to sha
    opt agent with scenarios
        W->>S: claim_eval, then finish_eval
    end
    C->>A: POST promote/test (If-Match sha)
    A->>S: promote_test
    C->>A: POST promote/live (If-Match sha)
    A->>S: activate, then desired_seq +1
```

*Look for: every promote call carries the sha, and the model eval is the only step that leaves the request.*

### What the gate checks

`run_gate` builds a list of named checks and passes only if all pass (`synapse/studio/ops.py:453`).

| Check | Applies to | Code |
|---|---|---|
| `validate` | all | `synapse/studio/ops.py:459` |
| `walk` | flow | `synapse/studio/ops.py:461` |
| `frozen` | agent | `synapse/studio/ops.py:463` |
| `red_team_present`, `judge_differs` | agent | `synapse/studio/ops.py:465`, `:467` |
| `scope_flows_known` | policy | `synapse/studio/ops.py:469` |
| `locks` | all | `synapse/studio/ops.py:470` |
| `supersede` | tool, guardrail, policy | `synapse/studio/ops.py:472` |

An agent with scenarios that passes these checks is left `queued`. A worker claims it, runs the scenarios on a model, and `finish_eval` decides (`synapse/studio/ops.py:564`, `:610`). The gate status values are `queued`, `running`, `failed` and `passed` (`synapse/studio/ops.py:33`).

### Limits of the gate

The model eval runs the agent's scenarios and red team tests with the shipped guards, but it is not a call. Four differences:

- It grades the model's words only. A call also says the advice disclosure in code before an advice answer, and a person offer after a low-confidence search. A scenario that expects either line can fail in the gate and pass in a call.
- It runs the knowledge and output checks once over a turn's words. A call runs them once per model round. Text spoken before a tool call is kept in the gate when a later search in the turn supplies a passage that supports it. A call drops it.
- A knowledge scenario with no passages is graded as an unsearched turn: no passages, and an unsupported claim becomes the refusal. A call would search the real store.
- A red team trial's mask keeps the numbers of the test's passages, treating them all as public. A call keeps only those of the public passages that support a reply.

### Promote to test, canary, live

`promote_test` needs the candidate state, the same sha, an intact body and a fresh gate. It then sets the test pointer (`synapse/studio/ops.py:861`). `promote_canary` splits a share of real calls to an agent candidate and repeats the live checks when the share is above zero (`synapse/studio/ops.py:876`).

`activate` runs `_checks` in a fixed order (`synapse/studio/ops.py:912`). The order is intact body, fresh gate, in test, impact seen (agents only), revalidate, locks current, supersede check. A new tool, guardrail or policy version must leave every active agent that uses it valid. An agent whose only issue is a raised tool tier stays active and is marked for a new gate (`synapse/studio/ops.py:927`).

### Risk class and approval

`risk_of` labels a change `R0` or `R1` from the two bodies and a table (`synapse/studio/lifecycle.py:104`, `synapse/studio/risk_table.json`). The label shows as "Raises risk" on the diff. Nobody else must approve it: one admin may do every step, with a fresh step-up (`synapse/studio/api/lifecycle.py:1`).

`approve` is an optional record that a person reviewed the candidate, bound to its sha and gate report. Nothing waits for it (`synapse/studio/ops.py:423`). `reject` turns a candidate down with a reason code (`synapse/studio/ops.py:437`).

## Rollback, retire, disable

Rollback is a new candidate built from an older version's body and locks. It goes through the same gate and promote path (`synapse/studio/ops.py:1025`). It is refused while the working draft holds edits that no version has (`synapse/studio/ops.py:1034`).

`retire` ends an active version unless an active object still uses it (`synapse/studio/ops.py:1076`). `disable` keeps the version active but marks it disabled (`synapse/studio/ops.py:1090`). The kill switch is a separate bundle flag, covered in [release-signing.md](release-signing.md) (`synapse/studio/ops.py:1106`).

## The flow editor

The flow editor is a canvas in the console. It does not own the rules. It asks the server to check the graph after each pause in editing, so the canvas and the gate cannot disagree.

```mermaid
flowchart LR
    E[Edit graph] --> D[Wait 500 ms]
    D --> P[POST flow-check]
    P --> V[publish_check]
    V --> I[Issues placed on steps and edges]
    I --> E
    E --> S[Save draft]
    S --> G[submit, then run_gate]
```

*Look for: the check and the gate run the same validator, so a green canvas means the gate's `validate` check passes.*

The hook `useValidation` waits `VALIDATE_DEBOUNCE_MS` (500) after edits stop, aborts a request still in flight, and drops a stale answer (`synapse/console/web/src/features/flows/editor/useValidation.ts:4`, `:23`). The route `/flow-check` is rate limited and resolves call targets against the studio's active flows, then `flows/` (`synapse/console/studio_api.py:718`). The palette comes from `/flow-catalogue`, the active set's tools, agents and lines (`synapse/console/studio_api.py:713`).

`check_graph` builds the document and runs `gate.check`, which is the validator plus, for a schema-2 document, the LangGraph compile check (`synapse/console/flows_api.py:493`, `synapse/flow/gate.py:44`). The studio's own check wraps the same function (`synapse/studio/blocks/flow.py:28`). On submit a graph-only flow is also refused while `FLOW_EXEC` is not `graph` (`synapse/studio/service.py:61`).

### The walk

`simulate.walk` finds the shortest event path to each step, then replays every edge through the real machine with a fake clock (`synapse/flow/simulate.py:47`). It reports an edge with no path, an unconfirmed state-changing action, and wrong events for a step type. The gate passes only when every edge is covered and no issue remains (`synapse/studio/ops.py:1126`). How a flow then runs is in [flow-execution.md](flow-execution.md).

## Entry points

| Symbol | Where | What it does |
|---|---|---|
| `ALLOWED`, `can` | `synapse/studio/lifecycle.py:11`, `:26` | Legal state moves |
| `risk_of` | `synapse/studio/lifecycle.py:104` | R0 or R1 label |
| `Studio.submit` | `synapse/studio/ops.py:292` | Draft to candidate |
| `Studio.run_gate` | `synapse/studio/ops.py:453` | Deterministic gate |
| `Studio.promote_test` | `synapse/studio/ops.py:861` | Set test pointer |
| `Studio.promote_canary` | `synapse/studio/ops.py:876` | Split live calls |
| `Studio.activate` | `synapse/studio/ops.py:896` | Candidate to active |
| `Studio.rollback_candidate` | `synapse/studio/ops.py:1025` | New candidate from old body |
| `flow.gate.check` | `synapse/flow/gate.py:44` | Validator and compile check |
| `flow.gate.run` | `synapse/flow/gate.py:63` | Gate for the `flows/` registry |
| `simulate.walk` | `synapse/flow/simulate.py:47` | Edge coverage walk |

## Not covered or unclear

- `flow.gate.run` gates flows in the file registry `flows/`, not studio flows (`synapse/flow/store.py:444`). The studio gate calls `check` and `walk` directly.
- The one-active-version-per-name rule is enforced in `activate`. Whether the store schema also enforces it was not read.
- The risk table's contents (`synapse/studio/risk_table.json`) are not listed here.
- The canary split's effect on call routing lives in call-state and is not traced here.
