# Running Synapse locally

One linear path from an empty Mac to a first call. Part 7 builds every construct the platform uses, one at a time, by hand or with `scripts/seed`. Both paths call the same routes, so each recipe stays true.

## 1. What this is

This guide takes an empty Apple silicon Mac to a first call with the Synapse stack. The stack is 14 containers (the agent runs two replicas, six are Langfuse) plus native Whisper on `127.0.0.1:8711`.

The first run uses the cloud model profile (Claude through the `ant` login) with `STACK_DEMO=1 STACK_MTLS=1`. The local profile (Ollama) is a variant in section 5.

## 2. Prerequisites

`scripts/preflight` checks podman, the VM size and mounts, ports and required files before `up`. It prints one line per failed check with the fix, and exits 1 if any check fails. Run it with the same flags you will give `up` (section 5), because the flags change the service list.

### 2.1 Tools

| Tool | Version | Install |
|---|---|---|
| uv | exactly `0.13.5` (`required-version` in `pyproject.toml`) | the uv installer for that version |
| Python | 3.14, already installed (`setup.sh` never downloads one) | `brew install python@3.14` |
| podman | current | `brew install podman` |
| node and npm | current | `brew install node` |
| git | current | `brew install git` |
| `ant` | cloud profile only | from Anthropic; this repo has no install steps |
| Ollama | local profile only | see [docs/local-models.md](local-models.md) |

`scripts/setup.sh` stops at the first missing tool and prints which one.

### 2.2 Podman machine

Podman runs the containers in a VM. `scripts/preflight` prints the size the stack needs on its first line: memory (the sum of the compose `mem_limit` values, 16192 MiB for the base stack), CPUs, 40 GiB of VM disk and 10 GiB free on the host disk. These are limits, not measured use.

```sh
scripts/preflight                 # first line: "the stack needs: ..."
podman machine init --cpus N --memory MIB --disk-size GIB
podman machine start
```

Use the numbers from that line for `N`, `MIB` and `GIB`. A machine that is too small fails `machine.cpus`, `machine.memory` or `machine.disk` with the `podman machine set` fix.

### 2.3 VM mounts

The VM mounts a fixed list of host folders. Podman's default machine mounts your home folder. If the clone and the fork checkouts (`$G`, default `~/github_space`) sit under `$HOME`, nothing more is needed.

A narrower mount list must hold the repo, `.pki`, `.secrets`, `results/stack`, `models` and the fork checkouts. `preflight` reports `machine.mounts` with the missing folders. Stop the VM, add the folders to its mounts, then `podman machine start`.

### 2.4 Ports

The stack binds these on `127.0.0.1`. `preflight` fails on any that another process holds, unless it is this stack.

| Port | Service |
|---|---|
| 8800 | call page and call-state |
| 8900 | console (8943 for the TLS console, `STACK_CONSOLE_TLS=1`) |
| 8901 | customer page |
| 9980, 9981, 9982/udp | LiveKit |
| 8711 | native Whisper |
| 3000 | Langfuse |
| 8713 | MLX speech, only with `STACK_TTS_MLX=1` |

### 2.5 Image policy

Two Langfuse images come from `cgr.dev/chainguard`. The VM's image policy must list that scope. `scripts/setup.sh` checks and prints the entry to add; it never edits the policy.

## 3. Clone and one-time setup

The repo is private. Sign in to GitHub first (`gh auth login`), then clone. `G` is the folder that holds the fork checkouts; it defaults to `~/github_space`.

```sh
git clone https://github.com/iamashraf/synapse.git
cd synapse
STACK_DEMO=1 scripts/setup.sh
```

`scripts/setup.sh` is safe to run again. It runs these steps, in order:

1. Creates the two locked uv environments, `.venv` (Synapse) and `.venv-stt` (Whisper).
2. Downloads and hash-checks the models (Whisper, Kokoro, bge, wespeaker) into `models/`.
3. Installs the `e2e/` packages with `npm ci`.
4. Pulls the pinned Langfuse images.
5. Clones the fork checkouts with `scripts/fetch_forks.sh`, at the commits pinned in `deploy/manifest.toml`.
6. Builds the three images with `scripts/build_images.sh`. `STACK_DEMO=1` adds the demo phone page to the app image.

Check: the script ends with `setup done`, and `podman image exists localhost/synapse-app:latest` exits 0. After a code change, rebuild with `STACK_DEMO=1 scripts/build_images.sh app`.

## 4. Certs, CA and secrets

All secrets are files. `.env` and `.secrets/` hold them (mode 600 in 700 folders), `.pki/` holds the local CA and the service certificates. Nothing prints a secret value.

```sh
scripts/synapse init --dry-run     # list what it would create
scripts/synapse init               # secrets and certificates; never overwrites
scripts/synapse trust-ca --yes     # trust the local CA in the login keychain
scripts/synapse doctor --brief
```

Check: `doctor --brief` exits 0. `up` also creates missing secrets, so `init` is optional but gives you the failure early. `init --leaf-hours N` sets the certificate lifetime (9 to 720); the renewer that `up` starts keeps leaves valid. [docs/setup.md](setup.md) has the lifetimes, rotation and the full check table.

## 5. Config

Two choices matter for a first run: the model profile and the flag set.

| Profile | Models | Needs |
|---|---|---|
| cloud (default) | Claude, `deploy/providers.toml` | `ant auth login` |
| local | Ollama on this Mac, `deploy/providers.local.toml` | Ollama running, models pulled; set `SYNAPSE_MODEL_PROFILE=local` |

On the local profile every prompt must be regated for the local model before its agent starts. See [docs/local-models.md](local-models.md) and [docs/model-providers.md](model-providers.md).

### 5.1 First-run flags

```sh
export STACK_DEMO=1 STACK_MTLS=1 STUDIO_USE_ANT_LOGIN=1     # cloud
export STACK_DEMO=1 STACK_MTLS=1 SYNAPSE_MODEL_PROFILE=local  # local
```

`stack.sh` remembers `STUDIO_USE_ANT_LOGIN`, `STACK_MCP`, `STACK_QUIC` and `SYNAPSE_MODEL_PROFILE` in `results/stack/choice.*`. Set one to `0` (or the profile to `cloud`) to drop it. `STACK_DEMO=1` is needed for every seed in part 7.

| Optional flag | Adds |
|---|---|
| `STACK_QUIC=0` | turns off QUIC, the default call transport under mTLS (WebRTC stays) |
| `STACK_TTS_MLX=1` | Kokoro speech on Metal, host-native on 8713 |
| `STACK_MCP=1` | MCP server and two sample apps (needs mTLS) |
| `STACK_CONSOLE_TLS=1` | console at `https://console.localhost:8943` (needs mTLS) |
| `STACK_OTEL=1` | operator telemetry (`scripts/stack.sh otel`) |

### 5.2 Cloud login

```sh
ant auth login
scripts/synapse doctor            # the ant.login check passes
.venv/bin/python -m synapse.providers status
```

`.env` is generated. [docs/environment.md](environment.md) lists the few variables you may set.

## 6. Bring up, group by group

### 6.1 Preflight

Run `scripts/preflight` with the flags from 5.1. It exits 0 and prints `preflight ok` when the machine can start the stack. Fix every `FAIL` line first; the table in section 13 lists the usual ones.

### 6.2 Start

`up` starts every group and waits until each is healthy. It starts the Podman machine if it is stopped, and stops with a message if a port is busy or the corpus folder is empty.

```sh
scripts/seed knowledge          # first: the corpus folder must hold documents (7.8)
scripts/stack.sh up
scripts/stack.sh status         # exit 1 if any service is unhealthy
```

`up` prints the call page, console and Langfuse addresses when it finishes. It is safe to run again: a stack that is up is checked, a partly-up stack is completed.

### 6.3 Where a failure sits

`status` has one row per service. Read the groups top to bottom.

| Group | Rows in `status` | Also check |
|---|---|---|
| Speech | `whisper`, `tts` | `whisper` is native; its log is `results/stack/stt.log` |
| Call transport | `livekit` | |
| Call data | `callstate`, `memory`, `knowledge` | |
| Agents | `agent-1`, `agent-2` | |
| Tracing | `langfuse-*` (six rows) | `curl --cacert .pki/ca/ca.crt https://127.0.0.1:3000/api/public/health` returns 200 |
| Console | not in `status` | `http://127.0.0.1:8900` loads; open that exact address |

`scripts/stack.sh logs SERVICE` shows one service. The studio and studio assistant are a compose profile that plain `up` does not start: `scripts/stack.sh studio` starts them, and the studio constructs in 7.4 to 7.12 need it.

## 7. Build the system, construct by construct

Each construct has a concept, what it needs, the steps by hand, the script, and a check. Build in this order. Every script takes `--dry-run` (show what would change, exit 3 if anything would), `--check` (change nothing, exit 3 on drift) and `--force`. Exit codes: 0 done, 1 a step failed (a rerun is safe), 2 usage error or a missing prerequisite, 3 as above. `scripts/seed list` shows the constructs and what each needs.

Most recipes call the console API. Sign in once, then send the CSRF token and the console origin on every request that is not a GET.

```sh
C=http://127.0.0.1:8900          # https://console.localhost:8943 when STACK_CONSOLE_TLS=1
curl -c jar -H "Origin: $C" -H 'Content-Type: application/json' \
  -d '{"username":"NAME","password":"..."}' $C/api/login
CSRF=$(curl -b jar -H "Origin: $C" $C/api/me | python3 -c 'import json,sys; print(json.load(sys.stdin)["csrf"])')
curl -b jar -H "Origin: $C" -H "X-CSRF-Token: $CSRF" ...
```

Scripts that call the console sign in as the seed operator. Its password is in `.secrets/seed/console.env`, section `[operator]`, and the staff seed (7.1) writes it. The script talks only to a console on loopback. It never prints a password.

### 7.1 Staff, roles and teams

Staff are the people who sign in to the console. A role decides what each person may do: an admin makes supervisors and flow designers, a supervisor makes agents. The sample bank here is the example data for the platform; nothing else in this part names it.

Needs: the stack up with `STACK_DEMO=1`.

By hand:

1. The console makes `superuser` on its first start and writes a one-time password to `.secrets/seed/console-bootstrap/bootstrap.env`, section `[bootstrap]`. Sign in as `superuser` with it and change the password. The console then removes the file.
2. Make an admin: Users page, add a user with the role `admin`, copy the invite code. The same with the API (every call after sign-in sends `Origin` and the `X-CSRF-Token` from `GET /api/me`):

```sh
curl ... -d '{"name":"op-1","roles":["admin"]}' $C/api/users
curl ... -d '{"username":"op-1","invite_code":"CODE","new_password":"..."}' $C/api/activate
curl ... -d '{"name":"Sample team"}' $C/api/teams
curl ... -d '{"team_id":"ID"}' $C/api/users/ID/team
```

3. The invite code is shown once. The new person opens `/activate` or calls `/api/activate` to set a password.

Script: `scripts/seed staff`. On the first run it signs in as `superuser` with the bootstrap password, changes it to a random one and drops it from memory (it stays a person's account), makes `seed-operator` (roles admin, supervisor, flow_designer) and writes its password to `.secrets/seed/console.env`, section `[operator]`. It then makes one sample supervisor, flow designer and agent and a team, and writes their passwords to `[staff]` in the same file. Later runs sign in as the operator and change nothing.

If a run stops after the superuser password changed, reset it inside the console container. Its database is the container's own volume, and only `/tmp` is writable there:

```sh
podman exec synapse-console-1 python -m synapse.console users reset-password superuser --out /tmp/reset.env
podman exec synapse-console-1 cat /tmp/reset.env
podman exec synapse-console-1 rm /tmp/reset.env
```

Check: `scripts/seed staff --check` exits 0. The Users page lists the operator and the three sample users.

### 7.2 Connectors

A connector is an outside system a tool may call: a host, a port and a path. Only the owner registers one, by editing a file. The console has no page for it on purpose.

Needs: nothing.

By hand:

1. Copy the template: `mkdir -p results/stack/connectors && cp seed/sample-bank/connectors.template.json results/stack/connectors/connectors.json`.
2. Edit it. Each entry names an `id`, a `host`, a `port`, a `path` and the params the model may fill.
3. Start the stack with `STACK_DEMO=1`. The console and the agent read the file at start, so a running stack needs `scripts/stack.sh recreate console agent`.

The sample connectors call the `demo-crm` container in `deploy/compose.demo.yaml`.

Script: `scripts/seed connectors`. It copies the template only when the file is absent, then checks that the console's loader accepts the file. `--force` changes nothing: the file is yours.

Check: `scripts/seed connectors --check` exits 0. The Tools page (`/tools`) offers each connector when you add a tool, or call `GET /api/connectors`.

### 7.3 Console tools

A console tool is a registered call to a connector. Agents can use a tool only when it is active. A tool moves through four states, one step at a time: draft, approved, canary, active.

Needs: 7.2, and an admin account.

By hand: on the Tools page add a tool, then approve it, move it to canary and activate it. The same with the API:

```sh
curl ... -d '{"name":"branch_lookup","title":"Branch details","connector":"demo_crm"}' $C/api/tools
curl ... -X POST $C/api/tools/branch_lookup/approve
curl ... -X POST $C/api/tools/branch_lookup/canary
curl ... -X POST $C/api/tools/branch_lookup/activate
```

Each call is one audited step. The console checks the tool checklist on every step and refuses a connector that is not registered.

Script: `scripts/seed console-tools`. It reads `seed/sample-bank/tools.json`, creates what is missing and finishes a half-moved tool. A tool with the same name on another connector is left alone: the console cannot edit one.

Check: `scripts/seed console-tools --check` exits 0, and each tool shows `active` on the Tools page.

### 7.4 Caller-data policy

The caller-data policy says what caller data agents may see and keep. Every agent is gated against it.

Needs: 7.1, and the studio started with `scripts/stack.sh studio`.

By hand: open `/workflows/sensitivity/<name>`, paste a sample from `seed/platform/sensitivity/`, then publish, gate and promote. The steps are in [Caller-data policy](running-locally/studio-constructs.md#caller-data-policy).

Script: none yet (see 7.20). Check: the version is live on the Workflows page.

### 7.5 Studio tools

A studio tool is a tool definition an agent binds to, versioned in the studio.

Needs: 7.3 and 7.4.

By hand: use the same five lifecycle steps on `/workflows/tool/<name>`. The MCP sample apps are optional here (`STACK_MCP=1`). The steps are in [Studio tools](running-locally/studio-constructs.md#studio-tools-guardrails-policies-templates).

Script: none yet (see 7.20). Check: the version is live on the Workflows page.

### 7.6 Guardrails and policies

A guardrail is a rule checked on every turn. A policy sets tool limits.

Needs: 7.5.

By hand: use `/workflows/guardrail/<name>` and `/workflows/policy/<name>`. No sample file exists. The steps are in [Guardrails and policies](running-locally/studio-constructs.md#studio-tools-guardrails-policies-templates).

Script: none yet (see 7.20). Check: the version is live on the Workflows page.

### 7.7 Templates

A template is prompt text that agents share.

Needs: 7.6.

By hand: use `/workflows/template/<name>`. No sample file exists. The steps are in [Templates](running-locally/studio-constructs.md#studio-tools-guardrails-policies-templates).

Script: none yet (see 7.20). Check: the version is live on the Workflows page.

### 7.8 Knowledge

The knowledge service answers from documents. The corpus is a folder of Markdown files that the service mounts. It is never in the image, so any source of Markdown files can fill it. The service indexes the folder when it starts, and an empty folder stops it.

Needs: nothing for the corpus (do it before `up`). Uploads need an admin account.

By hand, the corpus:

1. Pick a source folder. The default is `seed/sample-bank/knowledge/docs`.
2. Copy it: `mkdir -p results/stack/knowledge/docs && cp seed/sample-bank/knowledge/docs/*.md results/stack/knowledge/docs/`.
3. To use another folder for the corpus, set `KNOWLEDGE_CORPUS_DIR` to an absolute path before `up`.
4. If the stack is running, `scripts/stack.sh recreate knowledge` so it indexes again.

`scripts/stack.sh up` stops with `run first: scripts/seed knowledge` when the folder holds no document.

By hand, an upload: on the Documents page (`/knowledge/documents`) upload a file, then approve it. With the API, `POST /api/documents` takes `filename`, `content_b64`, `audience` and `tags`. Then `POST /api/documents/{id}/approve` takes `{"confirm": true, "confirm_id": "{id}"}`. Uploads live in the knowledge volume, not in the corpus folder.

Script: `scripts/seed knowledge`. `KNOWLEDGE_CORPUS_SOURCE` names another source folder. The script copies by sha256, leaves extra files alone, and removes them only with `--force`. It prints the restart command when it changed something.

Check: `scripts/seed knowledge --check` exits 0. After `up`, `scripts/stack.sh status` shows knowledge healthy.

### 7.9 Studio agents and eval scenarios

An agent is a prompt, tools, a guardrail and test scenarios as data. The gate runs the scenarios on a model.

Needs: 7.4 to 7.8.

By hand: use `/workflows/agent/<name>` with the samples in `seed/sample-bank/studio/agent/`, then confirm the impact before promote to live. On the cloud profile the gate costs money and takes minutes per agent. The steps are in [Studio agents and gating](running-locally/studio-constructs.md#studio-agents-and-gating).

Script: none yet (see 7.20). Check: the version is live on the Workflows page.

### 7.10 Voice prompts

Voice prompts are the file-based registry agents that the `flows/` lines use. A fresh clone holds the seed release.

Needs: 7.1.

By hand: promote a version on the Prompts page (`/prompts`), or record the seed release with `.venv/bin/python -m synapse.prompts.states record-seed AGENT --reason TEXT`. The steps are in [Voice prompts](running-locally/studio-constructs.md#voice-prompts).

Script: none yet (see 7.20). Check: the version is live on the Workflows page.

### 7.11 Gating on the chosen profile

An agent runs only on a model it passed on. A switch of profile needs a new gate.

Needs: 7.9 and 7.10.

By hand: gate each studio agent on its page. For a registry voice agent run `.venv/bin/python -m synapse.evals.regate AGENT --provider ENTRY --held-out pass --red-team pass` after you ran the sets. `regate` records the result you pass; it does not run the sets. The steps are in [Voice prompts](running-locally/studio-constructs.md#voice-prompts).

Script: none yet (see 7.20). Check: the version is live on the Workflows page.

### 7.12 Studio flows and bindings

A flow routes a call between agents. A binding puts a flow on a line.

Needs: 7.11.

By hand: draw the flow on the Builder page (`/builder/flows/<name>`), then publish, gate and promote kinds `flow` and `binding`. The steps are in [Studio flows and bindings](running-locally/studio-constructs.md#studio-flows-and-bindings).

Script: none yet (see 7.20). Check: the version is live on the Workflows page.

### 7.13 Lines

A line is a phone number or a name bound to one published flow version. A call that arrives on the line runs that flow.

Needs: 7.1, and the flow versions published first with `python -m synapse.flow publish <flow> <version> --reason TEXT`.

By hand: create a line with `POST /api/lines` and move it to another version with `POST /api/lines/{id}/bind`. The Phone numbers page rebinds a line.

```sh
curl ... -d '{"id":"help_line","label":"Help","number":"+44 20 7946 0000","flow":"general_help","version":"v001"}' $C/api/lines
curl ... -d '{"flow":"general_help","version":"v002"}' $C/api/lines/help_line/bind
```

A second create with the same flow and version changes nothing. A different binding for an existing line is refused and names the bind route.

Script: `scripts/seed lines`. The key is the line, the flow and the version, so a second run changes nothing. A line on another version is rebound. A line whose version is not published is reported `invalid` and never created.

Check: `scripts/seed lines --check` exits 3 on drift.

### 7.14 Retrieval settings

Retrieval settings are per-agent search options, such as how many passages to return.

Needs: 7.9. The agent must grant `search_knowledge`.

By hand: open the Answer search page (`/policies`), or `PUT /api/retrieval/settings/{agent}`. The steps are in [Retrieval settings](running-locally/studio-constructs.md#retrieval-settings).

Script: none yet (see 7.20). Check: the version is live on the Workflows page.

### 7.15 Escalation

Escalation queues decide which people can take a call an agent hands off. A queue has skills, hours, a ring time and a maximum wait. A map names the queue each agent uses.

Needs: 7.1, and the console running.

By hand: sign in as an admin or supervisor and save the whole routing document with `PUT /api/routing` (`queues`, `queue_map`, `skill_fallback_s`). `GET /api/routing` returns the same shape, so you can read it, edit it and save it back. A save replaces every queue, so a queue left out is removed. The routing mode is `PUT /api/routing/mode` with `{"mode": 0, "version": N}`.

Script: `scripts/seed escalation`, from `seed/sample-bank/escalation.json`.

Check: `scripts/seed escalation --check` exits 0 when the queues match the file.

### 7.16 Observers

Observers score live calls in the background and may propose a coach note or a flag. They have a daily model spend cap. Both settings are environment variables, so there is nothing to seed.

Needs: nothing. Set both before `up`.

By hand:

1. `OBSERVER_INTERVENTIONS` is a comma list of `coach`, `flag` and `lock`. Empty means score only.
2. `OBSERVER_SPEND_CAP_USD` is the dollars per UTC day. The default is 2, and it applies on the cloud profile only.

Script: `scripts/seed observers --check` reads both from your shell and rejects a bad value. It writes nothing.

Check: it exits 0.

### 7.17 Bank customers

Call-state starts with an empty bank. The sample customers (C1001, C1002) come from `seed/sample-bank/customers.json`. PINs and card endings are random and go to `.secrets/seed/bank/bank.env` (mode 600), never to the terminal.

Needs: the demo stack up (`SYNAPSE_DEMO_SEED=1`) and the date-of-birth pepper the stack made at `.secrets/demo/dob_pepper`.

By hand, in a throwaway container that mounts the call-state state volume and an output folder:

`python -m synapse.callstate seed-bank --out /out/bank.env --db /state/state.db`

Pass `--data FILE` to use another customers file. The command adds only the customers that are missing.

Script: `scripts/seed bank`.

Check: `scripts/seed bank --check` exits 0 when every customer is there and the credential file exists.

### 7.18 Test callers

Test callers (C2001 to C2006) are extra bank customers used for calls. They come from `seed/sample-bank/callers.json`. Their credentials go to the same `bank.env`.

Needs: 7.17.

By hand: `python -m synapse.callstate seed-callers --add --out /out/bank.env --db /state/state.db`, with the same mounts. `--data FILE` uses another callers file.

Script: `scripts/seed callers`. `scripts/seed callers --reset` replaces C2001 to C2003 with new credentials. Memory keeps their old call summaries.

Check: `scripts/seed callers --check`.

### 7.19 Audio fixtures and voice enrolment

Optional. Synthetic WAV files let you make a call without a microphone. A voiceprint lets one test caller pass voice verification. Never enrol a real person: the voice is synthetic.

Needs: the stack up with `tts`. Voice also needs the wavs.

By hand:

1. `DEMO_SET=generic scripts/demo_caller_wavs.sh results/stack/wavs` makes `enrol-1.wav` to `enrol-3.wav` from the stack's own speech service.
2. `ENROL_CUSTOMER=C2001 scripts/demo_voice_enrol.sh enrol results/stack/wavs` makes the key and the sealed store under `.secrets/demo/` and enrols the caller. It refuses if either already exists. `reenrol` puts a caller back into an existing store.

Script: `scripts/seed wavs`, then `scripts/seed voice`. `SEED_VOICE_CUSTOMER` picks the caller (default `C2001`).

Check: `scripts/seed voice --check` reads the sealed store on the host and exits 0 when the caller is in it.

### 7.20 Not seedable yet

`scripts/seed list` shows what a script builds. These constructs have no script, so build them by hand:

| Construct | Section | Why |
|---|---|---|
| Studio agents and flows with a model gate | 7.9, 7.11, 7.12 | waits on gate evidence tasks T4 and T5 |
| Caller-data policy, studio tools, guardrails, policies, templates | 7.4 to 7.7 | studio write path not scripted |
| Voice prompts and their gate | 7.10, 7.11 | `regate` takes the outcome from you |
| Retrieval settings | 7.14 | not built as a seed construct |
| Knowledge uploads | 7.8 | not built as a seed construct |
| Metrics profile | none | not built; nothing here uses it |

This version has no model mapping field and no single-sign-on login.

## 8. First sign-in and roles

The console is at `http://127.0.0.1:8900`. Open that exact address. Staff sign in with a name and a password; there is no single sign-on in this version.

### 8.1 First sign-in

1. The console makes `superuser` on its first start and writes a one-time password to `.secrets/seed/console-bootstrap/bootstrap.env`. Sign in as `superuser` with it and change the password.
2. Make the first admin: Users page, add a user with the role `admin`, give the person the invite code (shown once). Or `scripts/seed staff` (7.1) does steps 1 and 2 for you.
3. Without the console page, `scripts/synapse user add NAME --role admin` adds a user and prompts for the password in your terminal.

Check: the new admin signs in and sees the Users page.

### 8.2 Roles

A role decides what a person may do. Each role can create only the role below it.

| Role | Creates | Mainly does |
|---|---|---|
| `superuser` | `admin` | users, audit, erasure |
| `admin` | `supervisor`, `flow_designer` | users, teams, tools, studio, documents, retrieval |
| `flow_designer` | none | flows, lines, tools, studio build and promote |
| `supervisor` | `agent` | watch, coach and take over calls, routing mode, prompt release |
| `agent` | none | take calls on the Desk |

### 8.3 Make an agent ready

Calls that need a person wait for an agent who is Ready. Sign in as an `agent`, open the Desk (`/desk`) and set Ready. The Desk sends a heartbeat; with none for 45 seconds the agent counts as away and calls say nobody can answer.

## 9. First test call

Three steps, from no call to a call you speak in. A real call needs a published flow on a line (7.13) and gated agents (7.11). The smoke call needs neither.

### 9.1 Enrol a test caller

`scripts/enrol_caller` makes the test callers C2001 to C2006. It runs `scripts/seed callers`, so the bank must exist first (`scripts/seed bank`, 7.17). Credentials go to `.secrets/seed/bank/bank.env`, never to the terminal.

```sh
scripts/seed bank
scripts/enrol_caller --dry-run     # exit 3 when it would change something
scripts/enrol_caller               # add --voice for the audio and one voiceprint (7.19)
scripts/enrol_caller --check       # exit 0 when every caller is there
```

### 9.2 Headless smoke call

`scripts/smoke_call` places one silent call with a headless browser. The agent joins, speaks its fixed greeting and the call ends. It uses no microphone and no model request, and exits 0 when the greeting plays.

```sh
STACK_DEMO=1 STACK_MTLS=1 scripts/stack.sh up --test   # the test posture adds the page's ?test=1 hook
scripts/smoke_call --check                             # no call; checks node, e2e packages and the stack
scripts/smoke_call
```

The test posture lasts until the next plain `up`. Exit codes: 0 passed, 1 the call failed, 2 a prerequisite is missing, 3 for `--dry-run`.

### 9.3 First real call

1. Trust the CA (`scripts/synapse trust-ca --yes`) and allow the microphone for the page.
2. Open `https://127.0.0.1:8800/` (`http://` without mTLS).
3. Sign in as a test caller. Read its credentials from `.secrets/seed/bank/bank.env`, sections `[bank]` and `[callers]`.
4. Say hello and ask what the agent can do. End the call with the hang-up button.

A pass: the agent greets you in speech, answers in speech, and the call shows on the Live wall (`/wall`).

## 10. See the story

- Console: the Live wall (`/wall`) and a call's detail page (`/wall/<call id>`). Quality (`/quality`) holds finished calls.
- `scripts/call_story.sh CALL_ID` prints every stage of one call. `--json` prints it as JSON. It reads only, and exits 1 when a stage is missing.
- Langfuse at `https://127.0.0.1:3000/` (use `127.0.0.1`, not `localhost`). Find the call by its `sessionId`; one call is 5 to 20 traces. Sign in as `admin@synapse.local` with `.secrets/langfuse/admin_password`, or `viewer@synapse.local` with `.secrets/langfuse/viewer_password` for read only.
- `scripts/check_trace_completeness.py` checks that a call's traces are all there.

## 11. Health checks

| Check | Command | Reads |
|---|---|---|
| Secrets and certificates | `scripts/synapse doctor` (`--brief`, `--json`) | [docs/setup.md](setup.md) lists each id |
| Services | `scripts/stack.sh status` | one row per service; exit 1 if unhealthy |
| Models | `.venv/bin/python -m synapse.providers status` | each role, its provider and gate |
| Compose against config | `.venv/bin/python -m synapse.providers check --stack` | the ledger volume and enforce mode |
| Logs | `scripts/stack.sh logs SERVICE` | one service |
| Certificate deadlines | `.venv/bin/python scripts/pki.py status` | leaf and CA dates |
| Machine | `scripts/preflight` | podman, VM, ports, files |

The renewer that `up` starts renews leaves before they expire. If `pki.leaves` warns, see [docs/setup.md](setup.md).

## 12. Tear down and reset to scratch

### 12.1 Stop, keep data

```sh
STACK_CONFIRM_DESTROY=1 scripts/stack.sh down
```

`down` stops the containers and native Whisper. It keeps the volumes and every file.

### 12.2 Reset to a first run

`scripts/scratch_reset` wipes Synapse's app state. It builds its volume list from `deploy/compose*.yaml`, so a new volume is picked up. It stops the stack first.

```sh
scripts/scratch_reset --dry-run                    # lists every volume and folder; exit 3 if any exists
scripts/scratch_reset --confirm scratch-reset      # does it
```

The list includes `synapse_flows`, the live copy of the call flows. The tracked `flows/` folder is only the seed: `stack.sh up` copies it into that volume when the volume does not exist, so console flow edits never dirty git and a reset returns the lines to the shipped samples.

It also removes the seed credentials (`.secrets/seed`, `.secrets/demo/seed-callers.env`) and the voiceprint store with its key, since they name rows of the wiped volumes. It keeps the other `.secrets` files, `.pki`, `.env`, `models`, the Hugging Face cache, the `ant` login and the files under `results/stack` that hold your choices (`connectors`, `choice.*`, `staff_token`). Langfuse is shared with other tenants, so it stays unless you add `--langfuse` and `--confirm WIPE-ALL-TENANTS`, which deletes every organisation's traces.

After `up`, run the seeds again (part 7).

Back up first if the data matters: `scripts/backup.sh` ([backup and restore](runbooks/backup-restore.md)). On a shared machine, never run `podman system prune` or remove volumes you did not create.

## 13. Troubleshooting

These come from the messages the scripts print. They are not from a timed clean first run. Run `scripts/preflight` first: it covers the first four rows.

| You see | Cause | Fix |
|---|---|---|
| `uv 0.13.5 is required` | `setup.sh` pins the uv version | install that uv version |
| `machine.cpus`, `machine.memory`, `machine.disk` | the Podman VM is smaller than the stack needs | run the `podman machine set` line in the message, with the VM stopped |
| `machine.mounts` | a compose host path is not mounted in the VM | add the named folders to the VM mounts, then `podman machine start` |
| `port N/tcp is in use` | another process holds it | free it, or `scripts/stack.sh down` if it is this stack |
| `The Podman VM's image policy has no cgr.dev/chainguard scope` | two Langfuse images are refused | add the entry the script prints, then rerun `scripts/setup.sh` |
| `run first: scripts/seed knowledge` | the corpus folder is empty | run that command, then `up` |
| `STUDIO_USE_ANT_LOGIN=1 needs STACK_DEMO=1` (also `STACK_QUIC`, `STACK_MCP`) | a flag needs another flag | set the flag it names, or set this one to 0 |
| `ant.login` fails | not signed in to Claude | `ant auth login`, or use the local profile |
| `Whisper not answering on 127.0.0.1:8711` | native Whisper did not start | read `results/stack/stt.log` |
| `Langfuse is healthy in its container but 127.0.0.1:3000 does not answer` | Podman's port forward is stuck | `STACK_CONFIRM_DESTROY=1 scripts/stack.sh down`, then `up` |
| `compose up failed; see: scripts/stack.sh logs` | a service did not become healthy | `scripts/stack.sh logs SERVICE` |
| `scripts/seed X` exits 2 with `run first` | a construct it needs is missing | run the construct it names |
| `no e2e packages` from `smoke_call` | `npm ci` has not run | `cd e2e && npm ci --ignore-scripts` |
| Browser warns about the certificate | the local CA is not trusted | `scripts/synapse trust-ca --yes` |
| A call says nobody can answer | no agent is Ready | 8.3 |
