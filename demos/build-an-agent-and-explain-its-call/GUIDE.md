# Build an agent, call it, explain the call

Redo the demo by hand. Sign in to http://127.0.0.1:8900/ as `demo-admin-sup` (password in `secrets/demo-roster.md`). Ids are lowercase letters and underscores and can never be reused.

## 1. Tool

1. Workflows, New tool, enter an id, Create draft.
2. Title `Opening hours lookup`, identity level `Not verified`, kind `mcp`. The kind list opens the `Mcp` section.
3. Server `sample`, tool `branch_hours`, untick `Write`. Add param `branch` (enum: central, airport, harbour). Add results `branch` and `hours`.
4. Save draft, Test draft, Publish.
5. Versions, Actions for v1: Run gate, Promote to test, Promote to live (asks for your password). If the gate stays "Waiting", reload.

## 2. Specialist

1. Specialist agents, New agent.
2. Title, responsibility, what it does, how it speaks. Tick the tool. Identity `Not verified`.
3. Add test scenario: the caller asks "When does the airport branch open?". Give a tool result as `{"<tool id>":"{\"branch\":\"airport\",\"hours\":\"Daily 06:00-22:00\"}"}`. The model eval fails without one.
4. Save, Test, Publish, Run gate (about a minute, three trials). Check "Show the flows that use this specialist". Promote to test and live.

## 3. Flow

1. Builder chat, Start chat, and send: "Create a new flow with the id <flow id>. It has one agent step called help that uses the live specialist <agent id> with the tool <tool id>. If the caller asks for a person, escalate to the general queue. When it times out or reaches max turns, end the call."
2. Check the proposal, Save as draft, End chat, Open in Workflows. Test, Publish, release as above.

## 4. Line

1. Lines, Put a studio flow on a line: pick the flow, line id, name, a free number, `Callers`, Save as a draft.
2. Test, Publish, release.

## 5. Call and explain

1. On http://help.localhost:8901/ dial the number, Call us, and ask when the airport branch opens.
2. Live wall shows the line, flow version and agent. Open the call, then End call on the help page.
3. In Explain, read the flow engine, "What went wrong" and the call story. Open "Why" on the reply: prompt version and hash, flow step, Tool check, Tool run, timings, model, tokens and cost.

## Record the take

Run from the repo root.

```sh
export DEMO_OUT=$HOME/synapse-run/demo-out
ID=build-an-agent-and-explain-its-call
PKI_DIR=$PWD/.pki/live/agent-client scripts/demo_narration.sh $ID
PKI_DIR=$PWD/.pki/live/agent-client DEMO_SET=branch-hours scripts/demo_caller_wavs.sh $DEMO_OUT/wav-branch-hours
cd e2e && DEMO_CONFIRM=1 DEMO_ROSTER=$PWD/../secrets/demo-roster.md DEMO_FLOWS_DIR=$PWD/../flows \
  perl -e 'alarm 1800; exec @ARGV' npx playwright test -c demo/playwright.config.mjs demo/$ID.spec.mjs
cd .. && node scripts/demo_split_seats.mjs $DEMO_OUT/$ID
```

If the call cannot connect with a certificate error, the browser does not trust the current local CA. Trust it, or set `DEMO_SPKI` to the CA's public key hash:

```sh
export DEMO_SPKI=$(openssl x509 -in .pki/live/agent-client/ca.crt -pubkey -noout | openssl pkey -pubin -outform der | openssl dgst -sha256 -binary | base64)
```

If a take stops at the call, copy `admin.webm` and `cues.json` into `$DEMO_OUT/$ID/keep/`, rerun with `DEMO_CALL_ONLY=1` and the same suffix and number, then copy `keep/admin.webm` back.

`demo_split_seats.mjs` cuts the staff videos at each sync marker and runs the mux. The spec's ids are `opening_times_tool`, `opening_times_helper`, `opening_times_flow` and `opening_times_line` on +15550100188. A studio id is never free again, so a later take sets `DEMO_SUFFIX` (letters, e.g. `_b`) and a free `DEMO_NUMBER`.

Each narrated click starts at its line's `actAt` (seconds into the clip, in `narration.json`, set from the clip's word timings). After the take, check every cue in `cues.json`: `act - start` is at least `actAt`, and there is at least 0.8 s of quiet before the next line.
