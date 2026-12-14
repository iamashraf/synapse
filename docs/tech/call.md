# One call in depth

This page zooms into one voice call: how it starts, how the caller proves who they are, how a tool call is checked, how each turn is guarded, and how the call ends and is remembered. It adds the decisions and the code lines behind each step of [ref-call-path.md](../ref-call-path.md), which stays the one-screen overview.

Mode: explanation. Handoff to another agent and escalation to a person have their own page: [handoff-escalation.md](handoff-escalation.md).

## Join: call-state creates the call, the worker answers

The browser calls `POST /calls` (`synapse/callstate/app.py:2263`). Call-state checks the page's origin and the rate limit, then `start_call` resolves the line to a flow and pins the agent versions for the life of the call (`:2349`, `:2380`). It saves the call row first and dispatches the agent second, so a crash never leaves a worker for a call nobody stored (`:2410`, `:2431`).

```mermaid
sequenceDiagram
  participant B as Browser
  participant C as call-state
  participant L as LiveKit
  participant W as Agent worker
  B->>C: POST /calls (line)
  C->>C: policy, limiter, pin flow and agents
  C->>C: save call row
  C->>L: create room, create_dispatch
  C-->>B: room token, keypad token
  B->>L: join room, publish mic
  L->>W: job with call_id and worker token
  W->>C: caller_joined (sid)
  W->>B: greeting
```

*Look for: the worker token travels only in the dispatch metadata. The browser gets a room token and a separate keypad token.*

`dispatch_call` makes a fresh worker token for each attempt and stores its hash before the dispatch, so the worker's first request is never refused (`synapse/callstate/app.py:2297`). Dispatch retries three times (`:354`). A failed dispatch deletes the row and answers 502 (`:2432-2443`).

The worker starts at `entrypoint` (`synapse/workers/agent.py:282`). It reads the job metadata, builds its clients and starts the session with the first agent. The session wires speech to text, the model and Kokoro (`:230`, `:701`).

A line that exists but cannot run does not fail the call. The call starts with no flow and a stored start fault, and the worker hands the caller to a person (`synapse/callstate/app.py:2369`, `:2382`, `:2428`).

## Identity: voice first, then date of birth or keypad

Verification has three tiers: `unverified`, `voice_verified`, `strong_verified` (`synapse/tiers.py:7`). `MIN_TIER` says what each action needs (`:19`). Block actions need `voice_verified` only while voice enrolment is on. Balance, transactions, disputes, orders, memory recall and handoff need `strong_verified`.

```mermaid
sequenceDiagram
  participant M as Model
  participant W as Worker
  participant E as Embedder (local)
  participant C as call-state
  M->>W: verify_caller (level)
  W->>W: caller says customer id
  W->>E: clip, embed
  E-->>W: 256-float embedding
  W->>C: POST voice/verify (id, embedding)
  C-->>W: verified or attempts_left
  W->>C: POST dob (strong level only)
  C-->>W: strong_verified or attempts_left
  W-->>M: verified tier, or keypad told
```

*Look for: audio never leaves the worker. Only the embedding goes to call-state, which holds the stored templates.*

The model asks for verification with the `verify_caller` tool (`synapse/workers/tools/verify.py:49`). `run_verification` reads the tier, then runs only the steps still missing: a voice step, and a date-of-birth step at `strong` level (`synapse/workers/verify.py:447`, `:423`). With no embedder loaded, the voice step goes straight to the keypad (`:241-243`).

The embedder is a WeSpeaker ONNX model, hash-checked on load (`synapse/voiceprint/embedder.py:13`, `:16`). Call-state compares the probe with the stored template and applies the thresholds (`synapse/callstate/app.py:2576-2598`).

- A voice match sets `voice_verified` and builds the card handles (`synapse/callstate/app.py:2597`).
- At most 3 voice tries per call and 5 failures per customer per window (`:135-136`).
- A wrong probe, an unenrolled customer and a locked customer get the same answer and the same audit row.
- The date of birth step needs `voice_verified` first. A correct date sets `strong_verified` (`:2617`, `:2641`). Three wrong dates end the try. Five wrong dates in a day lock the customer until staff unlock.
- The keypad route checks customer id, PIN and card last 4. A pass sets `strong_verified` directly (`:2451`, `:2520`).

A new caller participant drops all verification. `caller_joined` with a different sid calls `drop_verification` (`synapse/callstate/app.py:3105`, `:2191`). Enrolment needs `strong_verified`, a spoken yes and at least 3 clips (`:2803`, `:1064`). Consent and template are stored together or not at all.

## Tool call: policy, tier, confirmation

The model never writes to the bank. It calls a worker tool, the worker calls an action route on call-state, and call-state decides and acts.

```mermaid
sequenceDiagram
  participant M as Model
  participant W as Worker
  participant C as call-state
  participant P as Policy
  M->>W: freeze_card tool
  W->>C: request_freeze (card handle)
  C->>P: authorize (subject, action, tier)
  P-->>C: allow, rule id
  C-->>W: read-back data, pending freeze
  W->>W: say read-back, hear yes (code, not model)
  W->>C: confirm_freeze
  C-->>W: confirmed
  W->>C: freeze_card
  C-->>W: frozen
```

*Look for: three calls, not one. The yes is heard and decided by worker code. The model never sees the answer.*

Every action route runs `run_counted` (`synapse/callstate/app.py:3372`). It checks the caller's sid, flow expiry and whether a person holds the call. Then one `decider.decide` call asks the policy engine (`:3407`). `authorize` checks deny rules first. Then it takes the first allow rule that matches the subject. That rule's conditions decide, and a failed condition gives a refusal with its reason. No match is the default deny `P29` and any error is `P-ERR`, both a refusal (`synapse/policy/engine.py:66`, `:15`). The decision names its rule id, and the audit row carries it.

The flow adds its own refusal on top of the policy (`synapse/callstate/app.py:3423`). A tool also has a per-call cap. At the cap the call goes to a person (`:3362-3367`, `:3425-3429`).

### Write confirmation

A bank write needs three steps in call-state: `request_freeze` stores a pending record, `confirm_freeze` stamps the yes, and `freeze_card` runs only on a stamped yes (`synapse/callstate/app.py:3504`, `:3511`, `:3516`, `:3520`). Rule P7a checks the yes is inside `CONFIRM_TTL`, 120 s (`synapse/policy/rules.py:67`, `synapse/callstate/app.py:152`).

On the worker, `ConfirmedAction` says the read-back, then listens (`synapse/workers/confirm.py:33`, `:83`). Code decides yes, no or unclear on the raw words, after the guard has screened them (`:151`, `:159`). An unclear answer asks once more, then drops (`:181-187`). A yes runs `confirm` then `act` (`:172-174`). The freeze tool uses it at `synapse/workers/tools/freeze.py:187`.

If review rules hold the tool, `hold_for_review` opens a staff review and the yes waits for the decision (`synapse/callstate/app.py:1733`).

## Turn: guard in, reply check out

```mermaid
flowchart LR
  S[speech] --> T[STT transcript]
  T --> G{screen_at}
  G -- flagged --> L[lock call, quote text]
  G -- clean --> K[mask, slots]
  L --> M[model]
  K --> M
  M --> R[sentence buffer]
  R --> X[MaskCheck, TeamNames]
  X --> V[Kokoro TTS]
```

*Look for: the screen reads the raw text. Only masked text is stored or sent on, and a flagged turn reaches the model as quoted data.*

`_screen_turn` runs before the model sees each caller turn (`synapse/workers/base.py:674`). It syncs the pinned policy, then `guard_turn` screens the raw text at the agent's level, `standard` or `strict` (`synapse/workers/common.py:951`, `synapse/guard/levels.py:11`). Clean text is masked with `mask_display`. A flagged turn is wrapped by `quote_untrusted` (`synapse/guard/__init__.py:24`, `:426`).

The system prompt holds the agent's instructions and code notes only. Caller data (recall, cards, the handoff record) follows the newest message as a quoted data block.

A flag is reported to call-state with `guard_flag` before the model can call a tool (`synapse/workers/base.py:718`, `synapse/workers/common.py:489`). Call-state sets `guard_locked` for the rest of the call. An injection-class flag also raises an escalation once per call (`synapse/callstate/app.py:3215`, `:3244`). The lock is also a fact the policy reads (`:835`), and the memory service refuses recall on a locked call (`:3133`). Which rules read the lock was not traced. The floor profile is standard screen, state-changing gate and 3 reply sentences (`synapse/guard/floor.py:34`).

The reply is held to a sentence end. `SentenceBuffer` splits it, and each sentence passes the check list before speech (`synapse/workers/output.py:19`, `:143`). `MaskCheck` masks numbers and `TeamNames` swaps internal team ids for titles (`:60`, `:71`, `synapse/workers/base.py:450`). Fixed lines said by code skip these checks.

## End: close, rating, memory

```mermaid
sequenceDiagram
  participant M as Model
  participant W as Worker
  participant C as call-state
  participant Mem as Memory service
  participant X as Extractor thread
  M->>W: end_call (first)
  W->>W: ask for feedback
  M->>W: end_call (second)
  W->>W: goodbye, drain session
  W->>C: closed (reason)
  W->>Mem: save transcript, summary
  X->>Mem: claim job
  X->>Mem: post fact ops
```

*Look for: the extractor runs in the worker's main process, never in a call's process, so no call waits on it.*

`end_call` is refused unless the call is voice, held by the assistant, with no keypad open and no person on it (`synapse/workers/closing.py:60`, `:119`). The first call asks for feedback. The next says goodbye and ends the call (`:110`, `:102`, `:86`). A short answer is turned into a 1 to 5 rating by a closed word map and the text is never stored (`:53`).

At shutdown the worker reports `closed` with the end reason, with retries (`synapse/workers/common.py:906`, `synapse/workers/agent.py:354-377`). Call-state allows one end per call. It clears the summary and any pending action, deletes the room and ends the escalation row (`synapse/callstate/app.py:4212`, `:3882`, `:3944`).

`save_call_memory` stores the masked transcript and a short summary through the memory service (`synapse/workers/common.py:1160`). Memory keeps only verified callers' transcripts. The save queues a job (`synapse/memory/app.py:384`, `:396`). The extractor thread starts with the worker's main process (`synapse/workers/agent.py:900`). It claims a job, makes one model call over the masked transcript and current facts, and posts add, update and delete ops. The service re-masks, caps and checks them (`synapse/memory/extract.py:61`, `:44`, `synapse/memory/app.py:482`). Setup is in [ops/memory.md](../ops/memory.md).

## Not covered, or unclear in the code

- The reviewer, usage and call-story steps that [ref-call-path.md](../ref-call-path.md) lists after hang-up are not traced here. Only `finish` and the memory path were read.
- The QUIC leg is in [ref-quic-mode.md](../ref-quic-mode.md). Chat and chat+voice channels differ in several steps and are not drawn.
- Flow steps and the graph engine are not covered. See [flow-execution.md](flow-execution.md).
- The policy rule table is not listed rule by rule.
