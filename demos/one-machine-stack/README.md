# One-machine stack

> Status: not recorded. The spec and narration are written; no live take or dry run has run. Times are filled in after the first accepted take.

Every service, Langfuse included, runs from one compose stack on one machine. Extras (demo accounts, mutual TLS, telemetry, local models, the observer) are overlays and profiles that stay off until a variable turns them on. One seat (operator), about 1 minute, 9 narrated lines.

## What it shows

| Screen | Command | What the screen proves |
|---|---|---|
| 1 | `scripts/stack.sh status` | Each service `running healthy`, the six Langfuse parts, and native Whisper |
| 2 | `awk ... deploy/compose.yaml` | The services in the base compose file, one line |
| 3 | `grep -n 'profiles:' deploy/compose.yaml` | Services behind the profiles `studio-assistant`, `otel` and `observer` |
| 4 | `ls deploy/compose*.yaml` | The overlay files, and the variables that switch them on (on-screen note) |

The spec refuses to record unless status exits 0 with every line `running healthy`, the six `langfuse-` lines and Whisper are present, the base file names agent, callstate, memory, knowledge, tts, livekit and two Langfuse services, the three profiles exist, and the overlays demo, mtls, otel and local-models exist.

## What it does not show

- Starting, stopping, resetting or rebuilding the stack. Each changes state (PL14 recreates one service).
- What each overlay changes inside a service.
- The count of services as a number. The narration says none, so a new service never makes it wrong.

## Seats and logins

One seat, the operator, in a terminal drawn as a plain page. No console login.

## Prerequisites

- The live stack is up and healthy. If the demo overlay is on, status also prints a `connectors` line; the spec allows it.
- `DEMO_REPO` names the main checkout (the compose files and the stack's podman state).
- Clips made: `scripts/demo_narration.sh one-machine-stack`.

## State it changes, and clean up

None. Every command is a read.

## Owner steps

None.

## Reproduce

```sh
export DEMO_OUT=$HOME/synapse-run/demo-out DEMO_REPO=$HOME/github_space/synapse
scripts/demo_narration.sh one-machine-stack
cd e2e && DEMO_CONFIRM=1 npx playwright test -c demo/playwright.config.mjs --headed demo/one-machine-stack.spec.mjs
cd .. && node scripts/demo_narrated_mux.mjs $DEMO_OUT/one-machine-stack $DEMO_OUT/one-machine-stack/operator.webm demos/one-machine-stack/one-machine-stack-demo.mp4
python3 scripts/check_demo_assets.py
```

Dry run: `DEMO_FIXTURES=1` (no command runs).

## Demo data

Synapse Bank and its customers are fictional. The screens show service names, health and file names only.

## Chapters

| Time | Chapter |
|---|---|
| tbd | Every service, healthy |
| tbd | One compose file |
| tbd | Profiles and overlays |

## Takes

| Run | Result |
|---|---|
| - | Not recorded yet |

## Before recording

- UNVERIFIED: the `awk` service list fits the screen and prints one name per top-level service (read from `deploy/compose.yaml`, not run).
- UNVERIFIED: `status` prints the six `langfuse-` lines by those names (from `SERVICES` in `scripts/stack.sh`).
