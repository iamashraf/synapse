# Routing runner

`scripts/routing_run.py` sends the front_door routing cases to the real model, one call per case, and prints which team each one routed to. It builds the request as the gate does: the agent's composed instructions and tool schemas from `seed/sample-bank/studio/agent/front_door.json`, the case's turns, no temperature, through the evals client (providers file, cache marks, usage ledger). It publishes nothing and writes only the file you give to `--out`.

Each line shows the case id, the caller line, the chosen team, the expected team, PASS or FAIL, milliseconds and tokens. The summary counts pass, fail, no_route (the model made no transfer), error (an outage or a bad script) and skipped. A no_route or an error is counted, never a crash.

To compare two prompts, pass `--baseline-prompt` with an older file, for example `git show dc1919f45:seed/sample-bank/studio/agent/front_door.json > /tmp/old_front_door.json`. Both prompts run on the same cases and a flip table lists every case whose route changed, marked FIXED, BROKEN or CHANGED. Ad hoc lines are `--utterance 'text'` or `--utterance 'text::team'` when you know the team; without one the line is shown but not graded.

The run is bounded. `--max-cost` (default 1.0 USD) skips the remaining cases once the spend reaches it, and a model with no price is refused. `--case-cap` (default 60) refuses a run that selects more cases per prompt.

```sh
.venv/bin/python scripts/routing_run.py --cases 1,31-35 --baseline-prompt /tmp/old_front_door.json \
  --utterance 'what was the cash machine fee abroad back in 2025' \
  --utterance 'how much is a foreign cash withdrawal with an Everyday debit card' --out /tmp/routing.json
```

Exit code 0 means every graded case passed, 1 means a fail, no_route or error, and 2 means the run was refused before any call.
