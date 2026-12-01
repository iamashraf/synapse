# Two flow engines: do it by hand

These steps compare the two engines from a terminal in the main checkout. Steps 2 and 4 spend model credit, and step 3 touches the stack.

## Before you start

- The stack is up (`scripts/stack.sh up --test`), the host `ant` login is valid, load1 is at most 4 and no other live run is going.
- Do not run it beside a voice take: each call resets the bank.

## Steps

1. Run `.venv/bin/python -m pytest -q tests/test_flow_engine_parity.py tests/test_flow_engine_conformance.py tests/test_flow_engine_langgraph.py`. Expect all passed. Free.
2. With the agent on `FLOW_ENGINE=direct` run `node e2e/parity-live.mjs --engine direct --live`. Paid. Expect five calls and `results/parity/direct.json`.
3. Recreate the `agent` service with `FLOW_ENGINE=langgraph` (recreate only; never down or prune).
4. Run `node e2e/parity-live.mjs --engine langgraph --live`. Paid. It refuses unless the worker's engine matches. Expect `results/parity/langgraph.json`.
5. Run `node e2e/parity-live.mjs --report results/parity/direct.json results/parity/langgraph.json`. Expect `Overall: **pass**` or `**fail**`, five scenario rows and a `Reply delay` line. Exit 0 pass, 1 mismatch, 2 inconclusive.
6. Put `FLOW_ENGINE` back to `direct`.

## Reset

Delete `results/parity/report-*.md` if you do not want it. Put the engine back to `direct`.
