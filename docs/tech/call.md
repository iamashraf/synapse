# One call in depth

This page zooms into one voice call: how it starts, how the caller proves who they are, how a tool call is checked, how each turn is guarded, and how the call ends and is remembered. It adds the decisions and the code lines behind each step of [ref-call-path.md](../ref-call-path.md), which stays the one-screen overview.

Mode: explanation. Handoff to another agent and escalation to a person have their own page: [handoff-escalation.md](handoff-escalation.md).

## Join: call-state creates the call, the worker answers

The customer page posts to the customer gateway, which calls `POST /calls` with the page's origin (`synapse/customer/app.py:171`, `synapse/callstate/app.py:2275`). Call-state checks the origin and the rate limit, then `start_call` resolves the line to a flow and pins the agent versions for the life of the call (`:2402`, `:2426`). It saves the call row first and dispatches the agent second, so a crash never leaves a worker for a call nobody stored (`:2464`, `:2485`).

![Join sequence: the customer page starts a session at the gateway, call-state saves the call and dispatches the agent through LiveKit, the page fetches a mic-only room token and joins, and the worker reports caller_joined and says the greeting](../diagrams/call-join.svg)

*Look for: the worker token travels only in the dispatch metadata. The gateway keeps the keypad token in its session. The page gets a mic-only room token from a second request (`synapse/customer/app.py:205`).*

`dispatch_call` makes a fresh worker token for each attempt and stores its hash before the dispatch, so the worker's first request is never refused (`synapse/callstate/app.py:2309`). Dispatch retries three times (`:355`). A failed dispatch deletes the row and answers 502 (`:2486-2497`).

The worker starts at `entrypoint` (`synapse/workers/agent.py:283`). It reads the job metadata, builds its clients and starts the session with the first agent. The session wires speech to text, the model and Kokoro (`:231`, `:702`).

A line that exists but cannot run does not fail the call. The call starts with no flow and a stored start fault, and the worker hands the caller to a person (`synapse/callstate/app.py:2422`, `:2435`, `:2482`).

## Chat: the first message opens the call

A chat has no greeting. The page starts the session when the caller sends the first message, so a greeting could only land below it (`synapse/console/web/customer/src/state/useCaller.ts:94`). The agent still adds the greeting to the model's history, so the model does not ask again for what the caller just gave (`synapse/workers/base.py:335`, `:965`).

![Chat sequence: the first message starts the session, call-state dispatches the agent, the worker long-polls for messages with the greeting in model history only, the message is guarded and stored, and the reply reaches the page over the chat stream](../diagrams/call-chat.svg)

The worker connects without waiting for a caller (`synapse/workers/agent.py:396`). Its `ChatReader` long-polls call-state for masked messages and feeds each one through the same turn screen as speech (`synapse/workers/chat_inbound.py:40`, `:89`). A chat never joins a room, so its first stored message marks the caller as joined (`synapse/callstate/app.py:4250`).

## Identity: voice first, then date of birth or keypad

Verification has three tiers: `unverified`, `voice_verified`, `strong_verified` (`synapse/tiers.py:7`). `MIN_TIER` says what each action needs (`:19`). Block actions need `voice_verified` only while voice enrolment is on. Balance, transactions, disputes, orders, memory recall and handoff need `strong_verified`.

![Identity sequence: the model calls verify_caller, the worker embeds a voice clip in process, call-state checks the embedding, then the date of birth at strong level, and the worker returns the tier or tells the caller about the keypad](../diagrams/call-identity.svg)

*Look for: audio never leaves the worker. The embedder runs inside the worker. Only the embedding goes to call-state, which holds the stored templates.*

The model asks for verification with the `verify_caller` tool (`synapse/workers/tools/verify.py:49`). `run_verification` reads the tier, then runs only the steps still missing: a voice step, and a date-of-birth step at `strong` level (`synapse/workers/verify.py:447`, `:423`). With no embedder loaded, the voice step goes straight to the keypad (`:241-243`).

The embedder is a WeSpeaker ONNX model, hash-checked on load (`synapse/voiceprint/embedder.py:13`, `:22`). Call-state compares the probe with the stored template and applies the thresholds (`synapse/callstate/app.py:2631-2653`).

- A voice match sets `voice_verified` and builds the card handles (`synapse/callstate/app.py:2652`).
- At most 3 voice tries per call and 5 failures per customer per window (`:136-137`).
- A wrong probe, an unenrolled customer and a locked customer get the same answer and the same audit row.
- The date of birth step needs `voice_verified` first. A correct date sets `strong_verified` (`:2672`, `:2696`). Three wrong dates end the try. Five wrong dates in a day lock the customer until staff unlock.
- The keypad route checks customer id, PIN and card last 4. A pass sets `strong_verified` directly (`:2506`, `:2575`).

A new caller participant drops all verification. `caller_joined` with a different sid calls `drop_verification` (`synapse/callstate/app.py:3160`, `:2203`). Enrolment needs `strong_verified`, a spoken yes and at least 3 clips (`:2858`, `:1066`). Consent and template are stored together or not at all.

## Tool call: policy, tier, confirmation

The model never writes to the bank. It calls a worker tool, the worker calls an action route on call-state, and call-state decides and acts.

![Tool call sequence: the model calls request_freeze, call-state asks the policy engine and stores a pending freeze, worker code reads it back and hears the yes, then confirm_freeze and freeze_card run, and the worker tells the caller and the model](../diagrams/call-tool.svg)

*Look for: three calls, not one. The model's tool is `request_freeze`, and it has no tool for `confirm_freeze`. The yes is heard and decided by worker code. The model never sees the caller's answer.*

Every action route runs `run_counted` (`synapse/callstate/app.py:3429`). It checks the caller's sid, flow expiry and whether a person holds the call. Then one `decider.decide` call asks the policy engine (`:3464`). `authorize` checks deny rules first. Then it takes the first allow rule that matches the subject. That rule's conditions decide, and a failed condition gives a refusal with its reason. No match is the default deny `P29` and any error is `P-ERR`, both a refusal (`synapse/policy/engine.py:66`, `:15`). The decision names its rule id, and the audit row carries it.

The flow adds its own refusal on top of the policy (`synapse/callstate/app.py:3480`). A tool also has a per-call cap. At the cap the call goes to a person (`:3419-3425`, `:3482-3486`).

### Write confirmation

A bank write needs three steps in call-state: `request_freeze` stores a pending record, `confirm_freeze` stamps the yes, and `freeze_card` runs only on a stamped yes (`synapse/callstate/app.py:3561`, `:3568`, `:3573`, `:3577`). Rule P7a checks the yes is inside `CONFIRM_TTL`, 120 s (`synapse/policy/rules.py:67`, `synapse/callstate/app.py:153`).

On the worker, `ConfirmedAction` says the read-back, then listens (`synapse/workers/confirm.py:34`, `:84`). Code decides yes, no or unclear on the raw words, after the guard has screened them (`:152`, `:160`). An unclear answer asks once more, then drops (`:182-188`). A yes runs `confirm` then `act` (`:173-175`). The freeze tool uses it at `synapse/workers/tools/freeze.py:187`.

If review rules hold the tool, `hold_for_review` opens a staff review and the yes waits for the decision (`synapse/callstate/app.py:1745`).

## Turn: guard in, reply check out

![Turn flow: speech becomes a transcript, screen_at reads the raw text, a clean turn is masked and a flagged turn locks the call and is quoted, the model replies, and each sentence passes the checks before Kokoro speaks it](../diagrams/call-turn.svg)

*Look for: the screen reads the raw text. Only masked text is stored or sent on, and a flagged turn reaches the model as quoted data.*

`_screen_turn` runs before the model sees each caller turn (`synapse/workers/base.py:701`). It syncs the pinned policy, then `guard_turn` screens the raw text at the agent's level, `standard` or `strict` (`synapse/workers/common.py:955`, `synapse/guard/levels.py:11`). Clean text is masked with `mask_display`. A flagged turn is wrapped by `quote_untrusted` (`synapse/guard/__init__.py:24`, `:457`).

A flag is reported to call-state with `guard_flag` before the model can call a tool (`synapse/workers/base.py:745`, `synapse/workers/common.py:493`). Call-state sets `guard_locked` for the rest of the call (`synapse/callstate/app.py:3272`). An injection-class flag also raises an escalation once per call when the agent's guard profile escalates on prompt injection. Under the `every_turn` gate any flag does (`:3305`). The lock is also a fact the policy reads (`:837`), and the memory service refuses recall on a locked call (`:3188`). The `call locked` condition reads it (`synapse/policy/conditions.py:31`). Which rules use that condition was not traced. The floor profile is standard screen, state-changing gate and 3 reply sentences (`synapse/guard/floor.py:34`).

The system prompt holds the agent's instructions and code notes only. Caller data (recall, cards, the handoff record) follows the newest message as a quoted data block.

The reply is held to a sentence end. `SentenceBuffer` splits it, and each sentence passes the check list before speech (`synapse/workers/output.py:19`, `:161`). `CodeSaysOffer` drops the model's own offer of a person while code owes that offer. `MaskCheck` masks numbers and `TeamNames` swaps internal team ids for titles (`:85`, `:60`, `:71`, `synapse/workers/base.py:464`). An agent with a guardrail adds a mask, topic and sentence-cap check (`synapse/guard/profile.py:82`). Fixed lines said by code skip these checks.

![Voice turn sequence: caller speech goes through LiveKit to the worker and speech to text, a flagged turn is reported to call-state, the model calls a tool through a call-state action route, and each checked reply sentence goes to Kokoro and back to the caller](../diagrams/call-voice-turn.svg)

## End: close, rating, memory

![End sequence: the model calls end_call, the worker asks for feedback, says goodbye, reports closed to call-state and saves the masked transcript, and the extractor thread later claims the memory job and posts fact ops](../diagrams/call-end.svg)

*Look for: the extractor runs in the worker's main process, never in a call's process, so no call waits on it.*

`end_call` is refused unless the call is voice, held by the assistant, with no keypad open and no person on it (`synapse/workers/closing.py:60`, `:119`). The first call asks for feedback (`:110`). A short feedback-only answer then makes code say goodbye and end the call (`synapse/workers/base.py:756`). Any other answer goes to the model, and a second `end_call` says goodbye (`synapse/workers/closing.py:102`, `:86`). A short answer is turned into a 1 to 5 rating by a closed word map and the text is never stored (`:53`).

At shutdown the worker reports `closed` with the end reason, with retries (`synapse/workers/common.py:910`, `synapse/workers/agent.py:355-378`). Call-state allows one end per call. It clears the summary and any pending action, deletes the room and ends the escalation row (`synapse/callstate/app.py:4285`, `:3952`, `:4017`).

`save_call_memory` stores the masked transcript and a short summary through the memory service (`synapse/workers/common.py:1164`). Memory keeps only verified callers' transcripts. The save queues a job (`synapse/memory/app.py:392`, `:406`). The extractor thread starts with the worker's main process (`synapse/workers/agent.py:901`). It claims a job, makes one model call over the masked transcript and current facts, and posts add, update and delete ops. The service re-masks, caps and checks them (`synapse/memory/extract.py:63`, `:46`, `synapse/memory/app.py:515`). Setup is in [ops/memory.md](../ops/memory.md).

## Not covered, or unclear in the code

- The reviewer, usage and call-story steps that [ref-call-path.md](../ref-call-path.md) lists after hang-up are not traced here. Only `finish` and the memory path were read.
- The QUIC leg is in [ref-quic-mode.md](../ref-quic-mode.md). Chat is drawn from start to first reply. Chat verification and the chat+voice switch are not drawn.
- Flow steps and the graph engine are not covered. See [flow-execution.md](flow-execution.md).
- The policy rule table is not listed rule by rule.
