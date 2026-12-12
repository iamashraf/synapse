# Running Synapse locally

One linear path from an empty Mac to a first call. Part 7 builds every construct the platform uses, one at a time, by hand or with `scripts/seed`. Both paths call the same routes, so each recipe stays true.

## 1. What this is
## 2. Prerequisites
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

### 7.16 Observers

Observers score live calls in the background and may propose a coach note or a flag. They have a daily model spend cap. Both settings are environment variables, so there is nothing to seed.

Needs: nothing. Set both before `up`.

By hand:

1. `OBSERVER_INTERVENTIONS` is a comma list of `coach`, `flag` and `lock`. Empty means score only.
2. `OBSERVER_SPEND_CAP_USD` is the dollars per UTC day. The default is 2, and it applies on the cloud profile only.

Script: `scripts/seed observers --check` reads both from your shell and rejects a bad value. It writes nothing.

Check: it exits 0.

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
## 10. See the story
## 11. Health checks
## 12. Tear down and reset to scratch
