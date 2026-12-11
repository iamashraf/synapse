# The Flow

Redo the demo by hand. Sign in to http://127.0.0.1:8900/ as `demo-admin-sup` (password in `secrets/demo-roster.md`). Ids are lowercase letters and underscores, and can never be reused. Studio ids take no digits.

The demo needs two live specialists and their tools. The tools `fnd_rate_m` and `fnd_hours` come from the Foundations demo. The specialists `exchange_rate_helper` and `branch_hours_helper` are built once (see Prep).

## 1. See what exists

1. Workflows, Kind: Specialist agent. The two specialists are live.
2. A flow can only use live agents. The gate checks it.

## 2. Describe the flow in the Builder chat

1. Builder chat, Start chat. Ask for a flow with a new id (for example `flw_rates_hours_ta`): a start step `rates` that uses `exchange_rate_helper` and the tool `fnd_rate_m`, a step `hours` that uses `branch_hours_helper` and the tool `fnd_hours`, a hand off to a person step (queue `general`) from `rates` only, and a step `done` that ends the call.
2. Name the hand off event in the request: `handoff_` plus the agent id, for example `handoff_branch_hours_helper`. A step name there makes the proposal invalid.
3. The proposal says "Waiting for you". Read it, then Save as draft, then Open in workspace.

## 3. Read the map

1. The header shows "Draft rev 1". The first box is Start.
2. Open `rates`. Parameters: Agent, Tools (only the ticked ones), Turn limit, Time limit. Nothing here says where the call goes.
3. Connections: one row per outcome. `Hand off: Branch hours helper`, `Hand off: human` (leads to the person step), `Turn limit reached` and `Timed out` (both lead to `done`).
4. Open `hours`: it can hand back to `rates`. Open the person step (queue `general`). Agent desk is where a person takes the call. Open `done`.

## 4. One edit by hand

1. Open `hours`, Connections. It has no way to a person. Add connection: target `person`, event Other event `handoff_human`, Add connection.
2. The header shows "No problems". Save: the pill reads "Draft rev 2".

## 5. Release

1. Submit. This makes version 1, which can never change.
2. Workflows, the flow. Run gate. For a flow the checks are: the object is valid against the current studio set, the flow walk covers every connection with no problem, every locked version is still current. Model evals show "Not run".
3. Promote to test. Promote to live (asks for your password). History lists each step.

## 6. Put it on a line

1. Phone numbers, Put a studio flow on a line. Studio flow: the new flow v1. Line ID, Name, Phone number (a free one), Who it takes: Callers. Save as a draft.
2. Test draft, Publish, Run gate, Promote to test, Promote to live. A line's gate has two checks: valid against the current studio set (the flow version exists and is bindable, the number is free) and locks.
3. Phone numbers lists the line under Studio lines with its Test and Live versions.
4. Audit log, Action `studio.promote_live`: the Actor column shows the person who promoted the line and the flow.

## Prep

`exchange_rate_helper` is a copy of an earlier specialist under a plain id: tool `fnd_rate_m`, guardrail `fnd_guard_m`. `branch_hours_helper` is an older id whose draft pointed at a tool that does not exist. Its draft was repaired (grant `fnd_hours`, title "Branch hours helper") and released as v2; v1 stays a candidate that never went live. Both are built off camera with:

```sh
cd e2e && DEMO_PREP=1 DEMO_CONFIRM=1 DEMO_ROSTER=$PWD/../secrets/demo-roster.md DEMO_FLOWS_DIR=$PWD/../flows \
  perl -e 'alarm 1500; exec @ARGV' npx playwright test -c demo/playwright.config.mjs demo/the-flow.spec.mjs
```

The canvas and the connection rows show an id spaced out (`branch_hours_helper` reads "Branch hours helper"), not the agent's title. This is why the ids above are the ones the narration says.

## Record the take

Run from the repo root.

```sh
export DEMO_OUT=$HOME/synapse-run/demo-out
PKI_DIR=$PWD/.pki/live/agent-client scripts/demo_narration.sh the-flow
cd e2e && DEMO_SUFFIX=_ta DEMO_CONFIRM=1 DEMO_ROSTER=$PWD/../secrets/demo-roster.md DEMO_FLOWS_DIR=$PWD/../flows \
  perl -e 'alarm 2400; exec @ARGV' npx playwright test -c demo/playwright.config.mjs --headed demo/the-flow.spec.mjs
cd .. && node scripts/demo_split_seats.mjs $DEMO_OUT/the-flow admin
```

- `DEMO_SUFFIX` (letters, for example `_ta`) gives a fresh flow and line id. `DEMO_NUMBER` sets another free number (default `+15550100193`).
- `DEMO_ONLY=build,release,line` records parts. `release` and `line` need `DEMO_FLOW` (an existing flow id).
- `DEMO_NOCARDS=1` skips the two opening cards, for rehearsal.
- The Builder chat writes the flow, so it can vary. The spec reads the saved draft. If the draft already has a `handoff_human` edge on the second agent, the spec removes that edge through the API before the workspace opens, and logs `FALLBACK`.
- The chat reply and the later parts are separate seats, cut at their sync markers.

Each narrated click starts at its line's `actAt` (seconds into the clip, in `narration.json`, set from the clip's word timings). After the take, check every cue in `cues.json`: `act - start` is at least `actAt`, and there is at least 0.8 s of quiet before the next line.
