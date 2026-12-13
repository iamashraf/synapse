# Observers and interventions

Observers are small model calls that judge a live call from the side and write scores. They can also propose three interventions: coach, lock and flag. This page explains who decides what and why an observer can never end or move a call. It is an explanation page. For the setup of a demo, see [3-human-in-the-loop.md](../3-human-in-the-loop.md).

## Who does what

Four observers and one reviewer run in the `observer` service (`synapse/control/service.py`). They read the masked call feed from call-state and never sit on the reply path (`synapse/control/engine.py:3`).

| Name | Judges | When | Output type |
|---|---|---|---|
| `guard` | the caller's line for injection risk | each caller line | `GuardOut`: risk none, low, medium, high |
| `sentiment` | the caller's mood | each caller line | `SentimentOut`: calm, frustrated, angry, distressed |
| `quality` | the agent's reply | each agent line after the caller spoke, not a fixed line | `QualityOut`: on_policy, grounded, progressed |
| `supervisor` | a guard result the rules cannot settle | on a conflict only | `SupervisorOut`: none, flag, lock |
| `reviewer` | the whole call | after hang-up | `ReviewOut` facts, scored by code |

Sources: `synapse/control/observers.py:28-60`, `synapse/control/service.py:116-135`. Call-state keeps the results in its own tables, apart from `call_events`, so an old call is never read as "not observed" (`synapse/callstate/observer_routes.py:1-9`).

## One forced tool call per observer

Each observer is one model call with the tool choice forced to one tool, whose schema is the output type. The reply must hold exactly one call of that tool, or the call fails with `NoToolCall` (`synapse/control/observers.py:111-113`, `:152-166`). The output is validated strictly and nothing raises to the caller (`:24-26`).

A failed call becomes a coverage status, not an exception: `error`, `timeout`, `spend_cap`, `no_prompt`, `no_model` and others (`synapse/control/engine.py:45-50`). The console shows a line with no status as "not reported". `Engine.observe` never raises, so one failing observer never stops another (`synapse/control/engine.py:111-120`).

## From a score to a proposal

Code, not a model, picks the intervention. `decide_mood` turns a sentiment label into a coach note or a flag, and `decide_guard` turns a risk into a lock or hands a conflict to the supervisor model (`synapse/control/supervisor.py:44-76`). The supervisor model sees signal labels only, never caller text, and chooses from `none`, `flag` and `lock` (`:79-91`).

```mermaid
sequenceDiagram
  participant F as call-state feed
  participant O as observer service
  participant C as call-state
  participant W as agent worker
  O->>F: poll /staff/events (masked lines)
  O->>O: judge line (forced tool call)
  O->>C: POST signals (guard, sentiment, quality)
  C-->>O: signal seq
  O->>O: decide_mood or decide_guard
  O->>C: POST interventions (kind, turn, evidence seq)
  C->>C: check kind, evidence, caps
  C-->>O: 204, or 409 audited
  W->>C: GET record
  C-->>W: coach code, if fresh
```

Look for: the observer posts its signal first and cites the signal's seq as evidence. Call-state checks the evidence again. The polling loop is `synapse/control/service.py:191-212`. The post is `synapse/control/client.py:83-86`.

## What call-state checks

Call-state decides, not the observer (`synapse/callstate/intervention_routes.py:8`). The route `POST /calls/{id}/interventions` applies these checks in order (`synapse/callstate/intervention_routes.py:115-148`):

1. The call has not ended (`synapse/callstate/intervention_routes.py:122`).
2. The kind is listed in `OBSERVER_INTERVENTIONS`. `end` parses only so it can be refused and audited (`synapse/callstate/intervention_routes.py:36`, `synapse/callstate/intervention_routes.py:124`).
3. No earlier row exists for (call, kind, turn). A repeat answers 204 and changes nothing (`synapse/callstate/intervention_routes.py:127`).
4. The evidence is valid, fresh and backs the kind (`synapse/callstate/intervention_routes.py:98-113`, table below).
5. A lock needs the escalation engine on, so no caller is locked out with no person asked (`synapse/callstate/intervention_routes.py:132`).

| Kind | Backing signals | Effect |
|---|---|---|
| `coach` | sentiment frustrated, angry, distressed | stores a fixed note code |
| `flag` | sentiment angry, distressed; guard medium, high | recorded; shows on the supervisor wall; the call does not move |
| `lock` | guard medium, high | sets `guard_locked`, then asks for a person once |

The backing pairs are `EVIDENCE` at `synapse/interventions.py:9-13`. Evidence must be a `call.signal` row of this call on one of the newest 6 transcript lines, and `turn` must be the newest evidence turn (`synapse/callstate/intervention_routes.py:31`, `:103-110`).

## Coach, lock and flag after the proposal

A coach note is a code from a fixed list. The text is written in code, never by a model (`synapse/interventions.py:23-27`). The worker adds the note once to the next turn's request, never into the saved context (`synapse/workers/base.py:130-139`).

```mermaid
stateDiagram-v2
  [*] --> Proposed: rules pick a kind
  Proposed --> NotSent: kind not listed, or no signal seq
  Proposed --> Posted: POST interventions
  Posted --> Refused: 409 (ended, not allowed, evidence, caps, no person)
  Posted --> Duplicate: same call, kind, turn (204, no change)
  Posted --> Stored: row in hitl_interventions
  Stored --> Told: worker adds coach note once (coach)
  Stored --> Stale: older than 120 s, never offered (coach)
  Stored --> Asked: person asked once (lock)
```

Look for: no state is stored per intervention. `NotSent`, `Refused` and `Stale` are outcomes read from logs, audit rows and a time check. Only the `hitl_interventions` row exists (`synapse/callstate/hitl.py:25-27`, `:62-64`).

Rules that must hold (not model checked):
- An observer never ends a call or moves it to another agent. `KINDS` has three members (`synapse/interventions.py:7`).
- A kind not listed in `OBSERVER_INTERVENTIONS` is refused with 409 and an audit row.
- One row per (call, kind, turn) from an observer (`synapse/callstate/hitl.py:67-70`).
- A call takes at most 3 coach notes, 20 s apart, from any source (`synapse/callstate/hitl.py:17-18`, `synapse/callstate/hitl.py:73-80`).
- A coach note is refused while a review is open or a person is awaited (`synapse/callstate/intervention_routes.py:88-89`).
- A lock commits first. A failed ask for a person never undoes it (`synapse/callstate/intervention_routes.py:146-147`).

The observer service keeps its own coach caps too: 3 notes and a gap of 3 turns (`synapse/control/supervisor.py:12-13`). Two layers apply the same idea with different units.

## Off by default

`OBSERVER_INTERVENTIONS` is a comma list of `coach`, `flag` and `lock`. Empty is the default and means score-only (`synapse/interventions.py:16-21`, `deploy/compose.yaml:196`). Any other word, including `end`, stops the start of call-state (`synapse/callstate/app.py:1254`).

The observer service reads the same variable. A bad value there is logged and the service proposes nothing (`synapse/control/__main__.py:90-93`). The demo overlay sets `coach,flag` and never `lock` for the observer (`deploy/compose.demo.yaml:11`, `:76`).

## The guard floor in the worker

The observer `guard` is a model and only scores. The worker also screens each caller turn with plain rules and can lock the call itself. A studio guardrail may raise the screen level, never lower it (`synapse/guard/profile.py:9-16`).

```mermaid
flowchart TD
  T[caller turn] --> S[screen_at: standard or strict]
  S -->|flagged| F[worker: POST guard_flag]
  F --> L[call-state sets guard_locked]
  L --> I{injection and prompt_injection in escalate_on, or gate is every_turn?}
  I -- yes --> E[ask for a person, once per call]
  I -- no --> K[locked, no escalation]
```

Look for: `strict` adds rules for links, code, markup, tool names and blobs on top of `standard` (`synapse/guard/levels.py:11-21`). The floor is `standard` screen, gate `state_changing` and a 3 sentence cap (`synapse/guard/floor.py:34`, `:20`). The effective profile takes the stricter screen and gate and the union of masks, topics and escalations (`synapse/guard/profile.py:9-16`). The lock and escalate logic is `synapse/callstate/app.py:3243-3255`.

## Not covered or unclear

- `Engine.handle` and `QUALITY_EVERY` (`synapse/control/engine.py:39`, `:104`) have no caller in this tree. The service submits quality per agent line instead.
- The page does not describe how an observer's model is bound or how its day cap works. See `providers.toml` and [ops/observability.md](../ops/observability.md).
- The review text path (masking, score to Langfuse) is only named here. The route is `synapse/callstate/observer_routes.py:160`.
- No TLA+ or other model check exists for the rules above.

## Entry points

| Symbol | File:line | What it does |
|---|---|---|
| `KINDS`, `EVIDENCE` | `synapse/interventions.py:7`, `:9` | the kinds and their backing signals |
| `allowed_kinds` | `synapse/interventions.py:16` | parses `OBSERVER_INTERVENTIONS` |
| `ObserverModel.ask` | `synapse/control/observers.py:133` | one forced-tool call |
| `Engine.observe`, `_propose`, `review` | `synapse/control/engine.py:111`, `:175`, `:248` | one line, the post, the post-call review |
| `decide_guard`, `decide_mood`, `ask_supervisor` | `synapse/control/supervisor.py:44`, `:60`, `:79` | rules and the supervisor model |
| `intervention` route | `synapse/callstate/intervention_routes.py:116` | the checks and effects |
| `evidence_refusal` | `synapse/callstate/intervention_routes.py:98` | evidence rules |
| `add_intervention`, `coach_refusal`, `latest_coach` | `synapse/callstate/hitl.py:62`, `:73`, `:83` | the stored row, caps, freshness |
| `coach_note` | `synapse/workers/base.py:130` | the worker adds a note once |
| `guard_flag` route | `synapse/callstate/app.py:3215` | worker lock and escalation |
| `screen_at` | `synapse/guard/levels.py:11` | standard or strict screen |
| `compute_sha` | `synapse/guard/floor.py:37` | hash of the floor |
