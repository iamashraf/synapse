# Running Synapse locally

One linear path from an empty Mac to a first call. Part 7 builds every construct the platform uses, one at a time, by hand or with `scripts/seed`. Both paths call the same routes, so each recipe stays true.

## 1. What this is
## 2. Prerequisites

`scripts/preflight` checks podman, the VM size and mounts, ports and required files before `up`. It prints one line per failed check with the fix.

## 3. Clone and one-time setup
## 4. Certs, CA and secrets
## 5. Config
## 6. Bring up, group by group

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

## 8. First sign-in and roles
## 9. First test call

`scripts/enrol_caller` makes the test callers (add `--voice` for the audio and voiceprint). `scripts/smoke_call` places one silent call and exits 0 when the agent greets; start the stack with `scripts/stack.sh up --test` first.
## 10. See the story
## 11. Health checks
## 12. Tear down and reset to scratch

`scripts/scratch_reset --dry-run` lists every volume and folder it would wipe, including `synapse_flows`, the live copy of the call flows. The tracked `flows/` folder is only the seed: `stack.sh up` copies it into that volume when the volume does not exist, so the console's flow edits never dirty git and a reset returns the lines to the shipped samples. `scripts/scratch_reset --confirm scratch-reset` does it. It also removes the seed credentials (`.secrets/seed`, `.secrets/demo/seed-callers.env`) and the voiceprint store with its key, since they name rows of the wiped volumes; run `scripts/seed` again after `up`. It keeps the other secrets, certificates, models and the ant login, and keeps Langfuse unless you add `--langfuse`.
