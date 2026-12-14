# Startup, setup and seeding

Mode: explanation. One shell script, `scripts/stack.sh`, starts the stack. It makes secrets, checks images, layers compose files by flag, starts Whisper on the host, waits for health and prints the addresses. This page covers the order of those steps, the setup and reset scripts around it, and the seed constructs that fill a running stack.

For the first-run commands see [1-start-cloud.md](../1-start-cloud.md) and [1-start-local.md](../1-start-local.md). For certificates see [2-certs-and-secrets.md](../2-certs-and-secrets.md).

## Three scripts, three jobs

| Script | Runs | Does |
|---|---|---|
| `scripts/setup.sh` | once per clone | Locked Python environments, model files, e2e packages, image pulls, image builds |
| `scripts/stack.sh up` | every start | Secrets, checks, compose, Whisper, health, addresses |
| `scripts/seed` | after `up` | Fills the running stack with staff, tools, lines and test data |

`setup.sh` never starts the stack. Its steps are `.venv`, `.venv-stt`, model files, e2e, pinned images and local images (`scripts/setup.sh:20`, `:22`, `:25`, `:39`, `:42`, `:70`). It refuses a Podman VM whose image policy lacks `cgr.dev/chainguard` (`setup.sh:44`).

## What `stack.sh up` does

`up` refuses early and creates late. Every check that can stop the run comes before the first container starts (`scripts/stack.sh:599`).

```mermaid
flowchart TD
    A[read remembered choices] --> B[otel gate, cookie check, corpus check]
    B --> C[mTLS prepare if STACK_MTLS=1]
    C --> D[start Podman VM if down]
    D --> E[ensure_env then ensure_* secrets]
    E --> F{stack already healthy}
    F -->|yes| G[recreate callstate only, print addresses]
    F -->|no| H[ports free, images present, manifest approved]
    H --> I[seed flows volume, provider check]
    I --> J[start Whisper, warm it]
    J --> K[compose up --wait]
    K --> L[report, Langfuse port check, ready]
```

Look for: the secrets are made before the health branch, so a running stack still gets its checks.

The order inside `up` (`stack.sh:599` to `:743`):

1. `STACK_OTEL=1` runs `otel_gate` first, so nothing else is touched if the held images are unapproved (`:600`, `:72`).
2. `corpus_check` stops the run when the knowledge folder has no `.md` file. Run `scripts/seed knowledge` before `up` (`:595`, `:604`).
3. `mtls_prepare` runs `scripts/pki.py` init, renew and check, then starts a renewer that restarts Langfuse on renewal (`:608`, `:161`).
4. `init_check` runs `python -m synapse.setup doctor --brief` and only warns, unless `SYNAPSE_REQUIRE_INIT=1` (`:609`, `:175`).
5. `ensure_env` creates `.env` with the LiveKit key id, then adds Langfuse ids (`:616`, `:350`). `ensure_secret_files` writes missing secret files at mode 600 and never overwrites (`:394`).
6. Several `ensure_*` calls make the audit key, staff token, studio secrets, knowledge tokens and flows lock (`:618` to `:623`).
7. `--test` sets `SYNAPSE_TEST_POSTURE=1` for this run only. A plain `up` clears it (`:628`).
8. `app_image_stale` refuses to recreate call-state onto a newer image than the workers, and builds the app image if its source label is old (`:635`, `:672`).
9. `seed_flows_volume` copies `flows/` into a new `flows` volume once (`:580`, `:684`).
10. `python -m synapse.providers check --stack` and `verify_manifest.py` stop the run on a bad egress host, key mount or unapproved entry (`:687`, `:689`).
11. Whisper starts natively on port 8711, under the mTLS server when `STACK_MTLS=1` (`:695`, `:699`).
12. `compose up -d --wait`, then `report` and `ready` (`:738`, `:739`, `:742`).

A partly-up stack is completed with `--no-recreate`, never torn down (`:644`, `:737`). `down` never removes volumes and refuses `-v` (`:774`). `report` lists each service and fails unless it reads `running healthy` (`:279`).

## Compose layers

`compose()` builds the file list with `set -- -f FILE "$@"`, so the last file added is the first on the command line and loses to earlier ones. Read the layering bottom to top (`stack.sh:77`).

| Flag | Overlay added | Needs |
|---|---|---|
| `STORE_BACKEND=postgres` (from `.env`) | `compose.callstate-pg.yaml` | none |
| `STACK_TTS_MLX=1` | `compose.tts-mlx.yaml`, plus `compose.tts-mlx-relay.yaml` on the local profile | none |
| `SYNAPSE_MODEL_PROFILE=local` | `compose.local-models.yaml`, plus `compose.local-models-mtls.yaml` under mTLS | none |
| `STACK_OTEL=1` | `compose.otel.yaml` and profile `otel` | owner approval of two images |
| `STACK_QUIC=1` | `compose.quic.yaml` | `STACK_MTLS=1`, forks |
| `STACK_DEMO=1` | `compose.demo.yaml`, plus `compose.demo-mtls.yaml` under mTLS | none |
| `STACK_CONSOLE_TLS=1` | `compose.console-tls.yaml` | `STACK_MTLS=1` |
| `STACK_MCP=1` | `compose.mcp-apps.yaml` | `STACK_MTLS=1` |
| `STACK_MTLS=1` | `compose.mtls.yaml` | none |
| `up --test` | `compose.test.yaml` | none |
| `STUDIO_USE_ANT_LOGIN=1` with `STACK_DEMO=1` | `compose.studio-ant-login.yaml` | none |

`COMPOSE_PROFILES` is forced empty so a caller's profile list cannot start the held services (`stack.sh:82`). The base is `deploy/compose.yaml`.

## Flags are remembered

`remember_choices` saves `STACK_MTLS`, `STACK_DEMO`, `STACK_MCP`, `STUDIO_USE_ANT_LOGIN` and `STACK_QUIC` to `results/stack/choice.<name>` on any command except `status` and `logs` (`stack.sh:13`, `:34`). It does the same for the model profile. A later `recreate` from a bare shell then keeps the overlay. A flag set to `0` drops the memory. A value that is not `0` or `1` stops the run.

`STORE_BACKEND` and `FLOW_EXEC` are different. They live only in `.env`. A shell value that disagrees is refused (`stack.sh:1070`, `:1074`). `FLOW_EXEC=graph` needs `STORE_BACKEND=postgres` (`:1079`).

## Reset scripts

Both reset scripts list first and change nothing without a confirm.

- **`scripts/scratch_reset`** runs `synapse scratch-reset` (`scripts/scratch_reset:4`). It runs `stack.sh down`, removes the named volumes and the host state under `results/stack`, and keeps `.secrets`, `.pki`, `.env`, models and the ant login (`synapse/setup/scratch.py:17`, `:22`, `:112`, `:118`, `:124`). The confirm phrase is `scratch-reset`. Langfuse volumes go only with `--langfuse` and the phrase `WIPE-ALL-TENANTS` (`scratch.py:13`, `:14`, `:101`).
- **`scripts/studio_reset.sh <demo|base> --yes`** resets only the studio. It stops call-state, studio-assistant and studio, deletes the studio database and everything under `/published`, restarts studio, sends one seed request, and starts call-state last (`scripts/studio_reset.sh:1` to `:12`). Call-state starts last because a fresh process has an empty replay watermark and accepts the new bundle (`studio_reset.sh:11`). See [release-signing.md](release-signing.md).

## The seed constructs

`scripts/seed` runs `python -m synapse.seeding` (`scripts/seed:6`). A construct is a plan and an apply. `run` first checks that each `requires` construct passes `--check`, then plans, then applies each change, and prints one line per object (`synapse/seeding/core.py:100`).

```mermaid
flowchart TD
    A[construct] --> B{requires pass --check}
    B -->|no| X[refuse, exit 2]
    B -->|yes| C{needs console}
    C -->|yes| D[sign in, wait for /api/health]
    C -->|no| E[plan]
    D --> E
    E --> F{dry-run or check}
    F -->|yes| G[print actions, exit 3 on drift]
    F -->|no| H[apply each create, update, remove]
    H --> I[after hook if anything changed]
```

Look for: `--dry-run` and `--check` plan but never apply. They differ in what counts as drift (`core.py:12`, `:13`).

Exit codes are 0 ok, 1 failed, 2 refused, 3 drift (`core.py:11`). Each construct has a class: `S` written through an API or file, `C` owner config, `K` derived, `B` repo data (`core.py:43`).

| Construct | Class | Needs | Console |
|---|---|---|---|
| `staff` | S | none | no |
| `connectors` | C | none | no |
| `console-tools` | S | `connectors` | yes |
| `bank` | S | none | no |
| `callers` | S | `bank` | no |
| `lines` | S | none | yes |
| `escalation` | S | none | yes |
| `knowledge` | S | none | no |
| `observers` | C | none | no |
| `wavs` | K | none | no |
| `voice` | S | `wavs` | no |

The list is in build order (`synapse/seeding/registry.py:4`). `all` runs them in that order and stops at the first failure or refusal (`synapse/seeding/__main__.py:42`). `--pack` picks `platform`, `sample-bank` or `slate:<name>` from `seed/` (`__main__.py:14`, `core.py:15`).

## Before a deploy

Run `scripts/studio_preflight.py` before you deploy code that changes the studio's checks. It reads a copy of the studio store and lists the live agents and tools that code would refuse. It writes nothing and uses no network.

```sh
scripts/backup.sh
.venv/bin/python scripts/studio_preflight.py results/backups/<UTC stamp>/studio/studio.db
```

It exits 1 when it lists anything. Fix each line before the deploy, or know what it costs. It exits 2 when the database is missing, and 3 when the database schema is newer than the code, so it scanned nothing.

It scans live versions and every agent version that is not active. Such a line ends in its state:

- `(rollback source)`: a retired version, once active. A rollback from it is refused until it is fixed.
- `(candidate)`: a pending version. Its activation is refused.
- `(rejected)`: a version that never went live. A rollback from it is refused too.

| Line | After the deploy | Fix |
|---|---|---|
| `agent <name> <version>: scenarios ...` or `red_team ...` | The agent still serves calls. Its next eval, red team rerun or rollback fails closed. A `(candidate)` line: its activation fails. | Edit that `system_extra` to the worker's own text, then gate the agent. |
| `agent <name> <version>: title title_menu_...` | The agent has no routing, so its title is its menu. It still serves calls; its next version is refused. | Give the agent a `routing.menu`, or change the title. |
| `tool <name> <version>: param pattern flagged ...` | The next bundle build drops the tool and each agent after `granted by`. | Change the pattern. |

After the deploy, seed `lost_card` again: its live scenarios still use the old cards text, which the gate now refuses. `podman exec synapse-studio-1 python -m synapse.studio.seed` releases it, and only it, since the other seed agents are unchanged. Its gate runs a model eval, which is a paid call.

Then run an eval of the live `general_help` and `products_loans` (paid, part of the ~$1). Their bodies are unchanged, so seeding never re-gates them, but the harness now grades them differently: seeds 06 to 08 take the answering path, and an uncited reply becomes the refusal. Their next edit, rerun or rollback runs under the new harness. The preflight checks text, not outcomes.

## Not covered

- The body of each construct's plan and apply, beyond its registry entry.
- `doctor`, `rotate`, `trust`, `ops` and `preflight` under `synapse/setup/`. `init` is a thin wrapper: it runs `stack.sh ensure-secrets`, then `pki.py init --if-absent` and `renew` (`synapse/setup/init.py:76`).
- `stack.sh studio`, `callstate-pg`, `otel` and `recreate`, except as flags above.
- Image build details in `scripts/build_images.sh`.

## Entry points

| Symbol | File:line | What it does |
|---|---|---|
| `up` | `scripts/stack.sh:599` | Start or complete the stack |
| `compose` | `scripts/stack.sh:77` | Layer overlays by flag |
| `remember_choices` | `scripts/stack.sh:13` | Persist overlay flags |
| `ensure_env` | `scripts/stack.sh:350` | Create `.env` and Langfuse ids |
| `report` | `scripts/stack.sh:279` | Health table of every service |
| `run` | `synapse/seeding/core.py:100` | Run one construct |
| `REGISTRY` | `synapse/seeding/registry.py:4` | Constructs in build order |
| `run` (scratch) | `synapse/setup/scratch.py:81` | Wipe volumes and host state |
