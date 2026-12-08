# 8. Flow Studio

A flow is the script a line follows: its steps, its specialist agents and its tools. This section shows how to validate, publish, bind and roll back a flow. The browser steps are unverified.

## What the code does

- A flow lives in `flows/<flow>/vNNN.yaml`. The registry is `flows/registry.json` and every change is a row in `flows/audit.jsonl`.
- A new version must pass validation and the publish gate before it becomes active.
- A line is bound to one flow version. The next call on that line uses it.

## Command line (verified)

Run these from the repo root with the project environment (`.venv/bin/python`). They sign as your OS user.

```sh
python -m synapse.flow status
python -m synapse.flow validate flows/lost_card_line/v005.yaml
python -m synapse.flow bind lost_card lost_card_line@v005 \
  --number +15550100003 --label "Lost or stolen card"
```

`validate`, `add`, `publish` and `rollback` check the flow against the studio's live agents. Set `STUDIO_DB` to a readable copy of the studio store (`/data/studio.db` in the studio container); without it they refuse.

`publish FLOW VERSION --reason TEXT` activates a version. `rollback FLOW --reason TEXT` makes the previous version active and rebinds every line that used the rolled-back one.

## In the console (unverified)

- Flows and Lines pages (admin): create a draft, validate, publish, bind to a line.
- Builder chat (admin): an assistant that helps write a flow. Start it with `STACK_DEMO=1 STACK_MTLS=1 scripts/stack.sh studio`.

## Schema 2 and the graph engine

A schema-2 flow document adds a typed `state` block, `set` and `when` on steps, and a `call` step. Only the graph engine can run these, so the validator calls such a document graph-only (`graph_only` in `synapse/flow/model.py`). The graph engine compiles the document to a typed LangGraph `StateGraph` (`compile_check` in `synapse/workers/flow_graph.py`).

- Validate and draft in the console return the compile errors and a picture of the compiled graph. The check builds the graph and never runs a node.
- Publish refuses a graph-only flow unless `FLOW_EXEC=graph` is set (`synapse/flow/gate.py`). The refusal reason is `graph_engine_off`.
- A v1 document keeps its hash and runs on either engine.

## Studio versions reach callers

After you promote a version to live, the studio publishes it within 5 seconds. Call-state loads it on the next call. Only live versions reach callers. The `test` environment never does.

A running call keeps the version it started with. A later promotion changes only new calls. A binding pins a flow version, so a new flow version alone does not move a line. Promote a new binding version to move it.

The kill switch makes every studio line unavailable within about one second. The main line (`flows/`) keeps working. A running call on a studio flow that uses only built-in agents continues.

## Demo: a builder-chat flow on a new line

Not verified on a live stack.

1. Rebuild the app image. Then recreate studio and call-state (you do this, nothing runs it for you). `scripts/stack.sh up` makes the bundle key. Then run `STACK_DEMO=1 scripts/stack.sh studio` (or `recreate studio callstate`).
2. Run `scripts/stack.sh secrets-check`. It lists `studio/bundle-keys/k0001.key` with mode 600.
3. In Workflows, open the builder chat. Ask for a flow named `demo_line_flow`. The front door opens with the fixed line `BACK_AT_MENU` instead of `GREETING`, so the caller can tell it from the main line. It hands to the lost-card team (built-in agents), or to an active studio agent you name. Accept the draft.
4. Open the flow `demo_line_flow`. Run Test, Publish, Run gate, Promote to test, then Promote to live (step-up password).
5. In the builder chat ask for a binding (kind `binding`) named `demo_line`. Give it: line `demo_line`, label "Studio demo", flow `demo_line_flow`, version `v001`, exposure `public`. Leave the number out: the chat refuses any message with 8 or more digits in a row as a possible secret (`synapse/studio/assistant/intake.py`). Accept it. Then add number `+15550100777` to the draft with `PUT /api/studio/blocks/binding/demo_line/draft` and the draft's revision in `If-Match`. The console has no field for it. Then run Test, Publish, Run gate, Promote to test and Promote to live.
6. Wait 5 seconds. In the customer simulator (`STACK_DEMO=1`) dial `+15550100777`. The caller hears the `BACK_AT_MENU` opening of the new flow. The call's `call.started` event names line `demo_line` and flow `demo_line_flow`.
7. Turn the kill switch on in Workflows (give a reason code). Dial `+15550100777` again. The line is refused as unavailable. The main line still works.

A `test_only` line is not reachable this way. Reach it with `POST /calls {"line": "demo_line", "test": true}` and `CALL_ALLOW_TEST_LINES=1` on call-state. The customer simulator and number dialling reach public lines only.
