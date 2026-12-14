# Build: assistant, prompt releases and the improvement loop

Type: explanation. Twin page: [design.md](design.md), which covers the studio lifecycle that every result here ends in.

Three mechanisms change what an agent says. The builder assistant helps an admin write studio drafts. Prompt releases move a voice or observer prompt through a gate into live use. The improvement loop proposes a better prompt and stops at a candidate. In all three, a model proposes and code or a person decides.

## Two prompt stores

Synapse keeps prompts in two places, and the pages below name which one applies.

| Store | Holds | Changed by |
|---|---|---|
| Studio agent versions | The `prompt` fields of a studio agent (`role`, `style`, `tool_notes`) | The lifecycle in [design.md](design.md) |
| `prompts/registry.json` | Voice and observer prompts, as files `prompts/<agent>/vNNN.md` | `synapse/prompts/states.py`, the console Prompts screen, the `promote` CLI |

## The builder assistant

The assistant is a chat that drafts studio blocks for an admin. It can read the catalogue and blocks, stage a proposal, and ask the admin to submit a draft. It cannot save, gate, approve or release anything. Only the admin's own click does that.

```mermaid
sequenceDiagram
    participant A as Admin (console)
    participant API as Studio API
    participant W as Assistant worker
    participant M as Model
    participant T as Tools and staging
    A->>API: POST message
    API->>API: parse, intake (secret blocks), store, enqueue
    W->>API: claim job
    W->>T: catalogue.read
    loop until say, a cap or an error
        W->>M: forced tool call
        M-->>W: one tool and its args
        W->>T: call_tool (policy, strict args)
    end
    T-->>A: proposal staged with diff and risk
    A->>API: accept (change ids)
    API->>T: validate, put_draft
```

*Look for: the model never writes. `accept` is a separate request from the admin, not from the worker.*

### Intake

A message passes `parse_message`, then `intake` (`message_post` in `synapse/studio/api/assistant.py`, `intake` in `synapse/studio/assistant/intake.py`). A secret in the text, such as a long digit run, a PIN cue, a JWT or a key block, blocks the whole message with `secret_in_message` before anything is stored. What passes is masked, and text that only looks like an injection is flagged, not blocked.

### The turn loop

`run_turn` runs one admin message as a loop of forced tool calls (`run_turn` and `_turn` in `synapse/studio/assistant/worker.py`). Before the loop it reads the catalogue for the model (the `catalogue.read` round in `_turn`). Each pass checks four caps, calls the model with a timeout, then runs the tool the model chose (the loop in `_turn`).

- Session turn cap, session token cap, daily token cap per admin.
- Tool calls per turn and wall-clock seconds per turn. A turn cap ends the turn but leaves the chat open.
- A crash still answers with a fixed message, so no turn stays pending (`run_turn`).
- A retried job that already staged a proposal is not run again (`AssistantWorker.run_once`).

The turn ends when the model calls `say`. A second open question before any proposal is refused with `propose_first`, and code ends the turn after one nudge (`_turn`).

### History, state note, compaction and limits

The model reads the chat as an append-only history. `LocalPort.history` sends every admin message (re-rendered, attachments quoted) and every `say` reply as stored. The tool rounds of earlier turns are left out, so each turn adds to the end and the cached prefix stays the same.

Each turn then adds one `catalogue.read` round. After its result comes a state note when the chat has proposals (`STATE_LEAD`, `state_note`). Code writes the note from the proposal table, never from model text. The newest `NOTE_REPLACED` (3) accepted saves carry the values they replaced, for an undo. Over `NOTE_MAX_BYTES` (4 KiB) the oldest entries are left out whole.

Past `COMPACT_AT_BYTES` (64 KiB) with at least `2 * COMPACT_KEEP_TURNS` admin turns after the last cut, the middle of the chat is left out once. The first message and the newest `COMPACT_KEEP_TURNS` (4) turns stay whole, and `COMPACTED_LINE` says how many turns went. The cut only moves forward (`set_compacted_through`).

The caps count each call by `counted_tokens`: input + output + cache reads and writes weighted by the model's price ratios. The hard caps (`session_tokens`, `daily_tokens_per_admin`) end the chat. The `_SOFT` caps only log and count once per crossing (`assistant_soft_limit`). The pre-check reserves only the output limit (`MAX_TOKENS`), so a chat can pass a hard cap by at most the one call that fit. The worst such call is a cache miss after compaction: 64 KiB is about 26k tokens at 2.5 bytes each, counted at 1.25 for the write (about 33k), plus `MAX_TOKENS` of output, about 34k. A reserve that large would end chats at about 26k of 60k that warm calls (3 to 5k) still fit.

### Tools

The list is fixed: `catalogue.read`, `blocks.read`, `flows.read`, `draft.propose`, `gate.request`, `results.read`, `say` (`TOOL_NAMES` in `synapse/studio/assistant/tools.py`). An argument model is strict, so an extra key such as `confirm` is refused and counted. The third misuse (an unknown tool or bad arguments) ends the session (`MAX_MISUSE` in `synapse/studio/assistant/tools.py`). Rights are the tool being on the list and the admin's own permission, read at call time (`effective_allowed` in `synapse/studio/assistant/tools.py`).

Only `draft.propose` and `gate.request` stage anything (`Staging.propose` and `Staging.stage_gate_request`). Both check permission inside, with the resource's facts (`_need` in `synapse/studio/assistant/tools.py`).

### Staging

`propose` validates the full body, diffs it against the draft or active version, and stores a proposal as `staged`, or `invalid` when the validator objects (`Staging.propose` in `synapse/studio/assistant/staging.py`). Three invalid rounds on one block stop further proposals (`MAX_FIX_ROUNDS`). A proposal expires after four hours (`PROPOSAL_TTL`). Risk comes from `lifecycle.risk_of` over the bodies, never from the model's words.

`accept` is admin-only and rechecks everything: session open, row not expired, revision and hash unchanged, body valid. It claims the proposal with a conditional update before it writes the draft (`Staging.accept`). `gate.request` only stages a request. The admin's confirm calls `ops.submit` as the admin (`Staging.confirm_gate_request`). The gate, approval and activation then follow [design.md](design.md).

## Prompt releases

A prompt version in `prompts/registry.json` is gated by the checks in `synapse/evals/gate.py`. The gate never writes the registry. The caller records its report. Operator steps are in [3-prompt-releases.md](../3-prompt-releases.md).

```mermaid
flowchart TD
    C[candidate file and registry row] --> F{frozen sections intact?}
    F -- no --> R[reject, no tokens spent]
    F -- yes --> K[run prompt checks, resample soft fails]
    K --> T[token count vs parent x 1.10]
    T --> D{held-out and red-team supplied and true?}
    D -- any false --> R
    D -- all true --> P[decision promote]
    D -- missing --> U[undecided]
    P --> H[record_gate, or change_state active]
```

*Look for: `undecided` is a real outcome. A missing token count or an unsupplied set never counts as a pass.*

### The gate

`gate` compares the candidate with the active version, hashes the exact bytes it grades, and counts tokens only when the count was measured on this text, tools and model (`synapse/evals/gate.py:112`). A soft fail is run up to two more times, and the case passes on two of three. A hard fail or an outage is final (`synapse/evals/gate.py:23`). The decision is `reject` on any failure, `promote` only when every part is true, else `undecided` (`synapse/evals/gate.py:112`).

The token limit is the parent's count times 1.10, or 1500 for a first version (`synapse/prompts/states.py:27`, `:28`).

### Promote and release

`promote` gates, saves the report under `results/evals/`, and applies the decision. With `--record-only` it keeps the report on the candidate so a person can release it (`synapse/evals/promote.py:28`). The console release calls `promote_problem`, then `change_state` (`synapse/console/prompts_api.py:307`, `:341`). A fresh password re-check is required.

`change_state` does not trust the report. `_check_promote` recomputes every claim from disk: hashes, token counts, case ids, frozen blocks and the shared rules (`synapse/prompts/states.py:155`, `:310`). A first version uses `_check_first_promote` instead (`synapse/prompts/states.py:204`).

### Prompt version states

```mermaid
stateDiagram-v2
    [*] --> candidate: add_candidate
    candidate --> candidate: record_gate
    candidate --> active: change_state (gate re-checked)
    candidate --> rejected: change_state
    active --> retired: replaced by a newer active
    active --> rejected: rollback (watch)
    active --> retired: rollback (person)
    retired --> active: rollback restores previous
```

*Look for: `rollback` swaps two versions in one save. The older one becomes active again.*

#### Rules that must hold

Not model checked. Read from `change_state` and `rollback` (`synapse/prompts/states.py:310`, `:373`).

- Only these moves exist. Any other raises `cannot move`.
- Promotion re-checks the gate from disk, so a hand-edited report cannot promote.
- A promotion retires the old active version and records it as `replaced` in the same save.
- `rollback` needs a previous version that is still `retired`.
- The registry lock is a per-kernel flock, so the CLIs and the console must run in the same kernel ([3-prompt-releases.md](../3-prompt-releases.md)).

`regate` grades the active prompt on another model and records the verdict per model, with no state change (`synapse/evals/regate.py:71`). The judge is never the subject model.

## The improvement loop

The loop proposes a better prompt and gates it. It never activates. A person releases or rejects the result.

```mermaid
flowchart TD
    B[baseline: score tune, held_out, red_team, watch] --> P[proposer writes one candidate]
    P --> A[add_candidate, measure tokens]
    A --> S[score held_out and red_team]
    S --> H{held_out up by margin and no regression?}
    H -- no --> G[gate with held_out false]
    H -- yes --> G
    G --> X{decision}
    X -- reject --> J[rejected and committed]
    X -- promote --> Q[record_gate: candidate for a person]
    X -- undecided --> N[left as is]
```

*Look for: the margin and regression test feed the gate as `held_out`. The gate, not the loop, decides.*

### File-registry loop

`loop_run` stops at `candidate` (`synapse/loop/run.py:139`). It refuses guard and citation prompts (`synapse/evals/gepa.py:52`). The proposer sees the tune scenarios only. The parts that decide:

- `held_out_ok` needs the candidate to beat the active held-out score by 0.05 (`synapse/loop/run.py:29`, `:45`).
- `no_regression` fails when a scenario the active version passed outright is not a pass now (`synapse/loop/run.py:49`).
- Red team must pass every scenario (`synapse/loop/run.py:179`).
- A run that stops on budget or time rejects its candidate with that reason and does not leave it looking gated.

`GepaProposer` runs the `gepa` library on the tune set (`synapse/loop/proposer.py:69`). `adjusted_score` subtracts half of any relative growth in prompt size, so a longer prompt must earn its cost (`synapse/loop/proposer.py:45`). A frozen-section change scores zero. `commit_change` stages only the change's files and commits with argument lists, no shell (`synapse/loop/gitops.py:9`).

After a person promotes, `watch` regrades a `watch` set. A score more than 0.2 below the previous version rolls back and marks the new one rejected (`synapse/loop/run.py:30`, `:121`).

### Studio agent loop

A staff member queues call findings from the console (`synapse/studio/routes.py:80`). The worker claims one request and asks the optimiser role for new `role`, `style` and `tool_notes` fields only (`synapse/studio/improve.py:31`, `:64`). It posts them to the studio, which copies everything else from the live version and creates a gated candidate (`synapse/studio/ops.py:340`). Grants, tier, guardrail and frozen safety text cannot change here. Only one open proposal is allowed, and the studio refuses a new one while the last candidate waits.

## Entry points

| Symbol | Where | What it does |
|---|---|---|
| `message_post` | `synapse/studio/api/assistant.py:105` | Intake and enqueue |
| `run_turn` | `synapse/studio/assistant/worker.py:184` | One admin message |
| `call_tool` | `synapse/studio/assistant/tools.py:383` | Policy and strict args |
| `Staging.propose` | `synapse/studio/assistant/staging.py:132` | Stage a body and diff |
| `Staging.accept` | `synapse/studio/assistant/staging.py:236` | Write the draft |
| `gate` | `synapse/evals/gate.py:112` | Prompt gate decision |
| `promote` | `synapse/evals/promote.py:28` | Gate, report, apply |
| `regate` | `synapse/evals/regate.py:71` | Grade active on another model |
| `change_state` | `synapse/prompts/states.py:310` | Registry move, claims re-checked |
| `rollback` | `synapse/prompts/states.py:373` | Restore previous version |
| `loop_run` | `synapse/loop/run.py:139` | One improvement run |
| `held_out_ok` | `synapse/loop/run.py:45` | Margin test |
| `no_regression` | `synapse/loop/run.py:49` | Regression test |
| `adjusted_score` | `synapse/loop/proposer.py:45` | Size penalty |
| `commit_change` | `synapse/loop/gitops.py:9` | Commit a registry change |
| `improve.work_once` | `synapse/studio/improve.py:64` | Studio agent rewrite |

## Not covered or unclear

- `optimise` in `synapse/evals/gepa.py:64` has no caller in `synapse/`, `docs/` or `scripts/`. Only `denied` from that file is used. The live proposer is `GepaProposer`.
- The console side of the assistant chat (`synapse/console/web`) is not traced.
- How the per-model gate of `regate` is read at call time is not traced.
- The prompt text the assistant runs on lives in `prompts/studio_assistant/` and is not described.
