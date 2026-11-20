# 8. Flow Studio (in progress)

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

`publish FLOW VERSION --reason TEXT` activates a version. `rollback FLOW --reason TEXT` makes the previous version active and rebinds every line that used the rolled-back one.

## In the console (unverified)

- Flows and Lines pages (admin): create a draft, validate, publish, bind to a line.
- Builder chat (admin): an assistant that helps write a flow. Start it with `STACK_DEMO=1 STACK_MTLS=1 scripts/stack.sh studio`.

The earlier browser runs (D8a, D8b-ui) predate the role change, so they do not count.

Verified: row 23. Rows 24 to 26 are unverified.
