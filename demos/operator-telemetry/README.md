# Operator telemetry

> Status: not recorded. The spec and narration are written; no live take or dry run has run. It also waits for the owner's image approval (below). Times are filled in after the first accepted take.

With telemetry on, every Synapse service sends spans and metrics to a collector. Operators read spans in Jaeger and metrics from a scrape endpoint, and an allow-list keeps customer, call, room and prompt text out. One seat (operator), about 1 minute, 10 narrated lines.

## What it shows

| Screen | Command | What the screen proves |
|---|---|---|
| 1 | `verify_manifest.py approved --all` | The owner's gate passed: `exit 0` |
| 2 | Jaeger `/api/services` | The Synapse services Jaeger has heard from |
| 3 | Jaeger `/api/traces?service=callstate` | Span names and every attribute key those spans carry; none names a customer, call, room, participant, prompt or transcript |
| 4 | the scrape endpoint, metric names | Metrics such as `http_server_request_duration...` |
| 5 | the scrape endpoint, `job` labels counted | One job per service |

The spec refuses to record unless the manifest check exits 0, Jaeger lists at least two of callstate, console and agent, call-state has at least one span, no attribute key matches the identifying words, and the scrape shows a request-duration metric and a `job` label.

## What it does not show

- Turning telemetry on, or the Jaeger web page.
- The log file `results/stack/otel/synapse.jsonl`.
- Langfuse. It has its own path and masking. A Jaeger span cannot be matched to a Langfuse session (call ids stay off the collector path).
- Token usage metrics. They exist only after model traffic, so the narration does not name them.

## Seats and logins

One seat, the operator, in a terminal drawn as a plain page. No console login.

## Prerequisites

- BLOCKED until the owner sets `approved = true` on the `otel-collector` and `jaeger` entries in `deploy/manifest.toml` (both are `false` today) and the images are pulled (`scripts/setup.sh`).
- Telemetry is on: `scripts/stack.sh otel` (add `STACK_DEMO=1`, `STACK_MTLS=1` to match the running stack) has run, and the stack has served traffic since, so call-state has spans. A recorded chat or call demo just before it does that.
- `python3` and `curl` on the host. `DEMO_REPO` names the main checkout.
- Clips made: `scripts/demo_narration.sh operator-telemetry`.

## State it changes, and clean up

None. Every command is a read. Keep `STACK_OTEL=1` on later `up` and `recreate` calls, or the services restart with telemetry off (runbook).

## Owner steps

1. Review and approve the two image entries (runbook, steps 1 and 2).
2. Run `scripts/stack.sh otel`. It recreates the app services with the collector's address, so record when no voice take runs.

## Reproduce

```sh
export DEMO_OUT=$HOME/synapse-run/demo-out DEMO_REPO=$HOME/github_space/synapse
scripts/demo_narration.sh operator-telemetry
cd e2e && DEMO_CONFIRM=1 npx playwright test -c demo/playwright.config.mjs --headed demo/operator-telemetry.spec.mjs
cd .. && node scripts/demo_narrated_mux.mjs $DEMO_OUT/operator-telemetry $DEMO_OUT/operator-telemetry/operator.webm demos/operator-telemetry/operator-telemetry-demo.mp4
python3 scripts/check_demo_assets.py
```

Dry run: `DEMO_FIXTURES=1` (no command runs).

## Demo data

Synapse Bank and its customers are fictional. The screens show service names, span names, attribute keys and metric names. They show no id, text or value from a call.

## Chapters

| Time | Chapter |
|---|---|
| tbd | The owner's gate |
| tbd | Spans in Jaeger |
| tbd | Metrics |

## Takes

| Run | Result |
|---|---|
| - | Not recorded yet |

## Before recording

- UNVERIFIED: the Jaeger JSON fields (`data[].spans[].operationName`, `tags[].key`) and the scrape's metric names (OpenTelemetry to Prometheus renames dots to underscores) are from the Jaeger and Prometheus formats, not from a live read.
- UNVERIFIED: the span list fits the 330 px screen. A long key list may need a smaller font or two screens.
