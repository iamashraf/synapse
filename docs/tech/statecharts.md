# State machines in one place

Reference. Each section lists one state machine: the diagram, the events, the rules that must hold and the code that defines the moves. The diagrams are copied from the owning pages, which explain the why. None of these machines is model checked. The rules below are read from the code, not proved.

The next step is a TLA+ model of two machines: escalation, and intervention with handoff. They hold the most concurrent moves, so a checker finds the most there. Until then the rules are a checklist for review and tests.

## Studio version lifecycle

Owner: [design.md](design.md). Model checked: no.

![Lifecycle of a studio block version: a draft becomes a candidate by submit, propose or rollback; a candidate is activated or rejected; an active version ends retired](../diagrams/version-lifecycle.svg)

Events: `submit`, `propose` and `rollback` start a candidate. `gate`, `approve`, `promote_test` and `promote_canary` leave it a candidate. `activate`, `reject`, `supersede` and `retire` change state. `disable` and `regate` leave an active version active.

Rules that must hold:
- Only three pairs may move: candidate to active, candidate to rejected, active to retired (`synapse/studio/lifecycle.py:11-15`).
- `_move` refuses any other pair with `Refused("state")` (`synapse/studio/ops.py:285-287`).
- Gate, test and canary are marks on a candidate, not states. They are history rows with the same state on both sides (`synapse/studio/lifecycle.py:17-18`).
- Rollback makes a new candidate from an old body. It never restores a version in place (`synapse/studio/ops.py:1025`).

Code:

| Move | Where |
|---|---|
| Allowed pairs | `synapse/studio/lifecycle.py:11` `ALLOWED`, `:27` `can` |
| Single move gate | `synapse/studio/ops.py:285` `_move` |
| submit, propose | `synapse/studio/ops.py:292`, `:340` |
| approve, reject | `synapse/studio/ops.py:423`, `:437` |
| promote_test, promote_canary | `synapse/studio/ops.py:861`, `:876` |
| activate | `synapse/studio/ops.py:896` |
| rollback candidate | `synapse/studio/ops.py:1025` |
| retire, disable | `synapse/studio/ops.py:1076`, `:1090` |

## Escalation

Owner: [handoff-escalation.md](handoff-escalation.md). Model checked: no.

![Escalation state machine: from no row a trigger opens queued, a take-over opens live, and nobody signed in or outside hours gives unstaffed; queued moves to offered, connecting and live, live returns to the AI or closes, and every open state closes when the call ends](../diagrams/handoff-escalation-states.svg)

Events: `Trigger` (with a reason such as R1, R2, R22), `Offer`, `Decline`, `RingExpired`, `Accept`, `TrackSeen`, `ConnectTimeout`, `MaxWait` (and `MaxWait:R23`), `Cancel`, `HandBack`, `MediaLost`, `TakeOver`, `ReassureDue`, `Transfer`, `CallEnded`.

Rules that must hold:
- The three final states have no outgoing edge. `CallEnded` on a final state keeps the state and has no effects (`synapse/escalation/machine.py:181-183`).
- `CallEnded` closes any open state (R15).
- A second trigger on an open row keeps the state (R18).
- R16 (trigger on a `returned` row) is in `TABLE` but unreachable: the engine looks up open rows only (`synapse/escalation/engine.py:311-324`).
- `step` is pure. It reads no clock and does no I/O (`synapse/escalation/machine.py:213`).

Code:

| Item | Where |
|---|---|
| Open and final states | `synapse/escalation/model.py:27-28` |
| Transition table | `synapse/escalation/machine.py:136` `TABLE` |
| Open a row | `synapse/escalation/machine.py:162` `open_escalation` |
| Step function | `synapse/escalation/machine.py:213` `step` |
| Timers | `synapse/escalation/engine.py:639` `_tick` |

## Prompt version

Owner: [build.md](build.md). Model checked: no.

![Prompt version states: a candidate becomes active or rejected, an active version is retired or rejected, and a retired version can be restored to active](../diagrams/build-prompt-states.svg)

Events: `add_candidate`, `record_gate`, `change_state`, `rollback`.

Rules that must hold:
- Only candidate to active, candidate to rejected, and rollback moves exist. Any other raises `cannot move` (`synapse/prompts/states.py:332`).
- Promotion re-checks the gate from disk (`synapse/prompts/states.py:310`).
- Promotion retires the old active version in the same save (`synapse/prompts/states.py:323-326`).
- `rollback` needs a previous version still `retired` (`synapse/prompts/states.py:373`, `:383`).

Code: `add_candidate` at `synapse/prompts/states.py:234`, `record_gate` at `:338`, `change_state` at `:310`, `rollback` at `:373`.

## Flow step moves

Owner: [flow-execution.md](flow-execution.md). Model checked: no. This is the engine's rule. Each flow document adds its own steps and `on` tables.

![Flow position states: the call starts at a step that waits for an event, apply either refuses and leaves the position unchanged or enters the next step, which waits again or ends the call; handoff_human or over_limit moves to an escalate step, and a hand back or cancel restores the saved step](../diagrams/flow-machine-states.svg)

Events: any name in a step's `on` table, plus `timeout` and `max_turns`.

Rules that must hold:
- Only an event in the step's `on` table moves the position.
- A refused move leaves the position unchanged.
- The transition count only grows. At 200 the next move is refused (`synapse/flow/machine.py:7`, `:54-55`).
- `timeout` moves only when due, less a grace of `TIMEOUT_GRACE_S` (`synapse/flow/machine.py:52-53`).
- An escalate step is not final. A hand back or cancel restores the saved step (`synapse/callstate/flowstate.py:109-118`).
- An open offer of a person holds the step timeout (`synapse/callstate/flowstate.py:148-156`).

Code: `start` at `synapse/flow/machine.py:43`, `apply` at `:47`, `turn` at `:64`, `due` at `:73`, `Refused` at `:24`.

## Kill switch

Owner: [release-signing.md](release-signing.md). Model checked: no.

![Kill state of one reader: Unseen goes to Off or Killed on the first verified record, Off goes to Killed on kill=true, Killed clears only on a newer kill=false, and after that a kill=true or a bad record kills again](../diagrams/signing-kill.svg)

Events: a verified `KILL` record with `kill` true or false and a `seq`, a missing record, an unverified record, a record below the watermark.

Rules that must hold:
- A record below the watermark never turns kill off.
- After a verified `kill=on`, only a verified record with a higher `seq` and `kill=false` turns it off.
- A missing, unverified or replayed record reads as kill once any verified `kill=on` was seen. That memory is never cleared while the reader runs (`synapse/studio/bundle.py:171-174`).
- The watermark lives in the reader's memory (`synapse/studio/bundle.py:72`).

Code: `read_kill` at `synapse/studio/bundle.py:164`, `_write_kill` at `:179`, `kill_switch` at `synapse/studio/ops.py:1106`.

## Intervention lifecycle

Owner: [observers-interventions.md](observers-interventions.md). Model checked: no. Partial: the code stores no state per intervention. The diagram names outcomes, and only `Stored` is a row.

![Intervention outcomes: a proposed kind is not sent, or posted; a post is refused, a duplicate, or stored; a stored coach is told once or goes stale after 120 s, and a stored lock asks a person once](../diagrams/observers-intervention-states.svg)

Events: an observer proposal, the post to call-state, the worker's next turn, a person asking.

Rules that must hold:
- An observer never ends a call or moves it. `KINDS` has three members (`synapse/interventions.py:7`).
- One observer row per (call, kind, turn) (`synapse/callstate/hitl.py:67-70`).
- At most 3 coach notes per call, 20 s apart (`synapse/callstate/hitl.py:17-18`, `:73-80`).
- A coach note older than 120 s is not offered (`synapse/callstate/hitl.py:19`).

Code: `add_intervention` at `synapse/callstate/hitl.py:62`, `coach_refusal` at `:73`, `latest_coach` at `:83`, table at `:25`.
