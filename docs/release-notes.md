# Release notes

Changes an operator must know before upgrading or rolling back. Each entry says what changes at upgrade and what to do.

## Connector tools: one path, request ids, a person after a library error close (branch `feat/tr-gaps`)

| What | Effect | Action |
|---|---|---|
| Owner connector file | A param given as a bare regex string stops start-up. Every param is `{"pattern": ...}`, and `retries` defaults to 1 | Rewrite any bare-regex param before the upgrade. The shipped `deploy/demo-connectors.json` is already in this form |
| Breaker routes | `connector_call` and `connector_result` need `req` (32 hex). A `cancelled` report with no grant answers 200 and writes no row | Recreate call-state before the workers (the existing rule). An old worker on the new call-state gets the unavailable line for connector tools until it is recreated |
| Console tools | A new tool name needs an underscore (`branch_hours`, not `weather`) | None for existing tools |
| Console reads | `GET /api/calls/{id}/turns` and `/explain` answer 429 after 20 a minute per console session | None |
| Traces | A connector tool's result reaches Langfuse when its connector is `data_class: public` | None |
| Faults | After a library error close the job stays in the room while a person may come. The watcher never ends a call as "no agent" while a person has it or is queued for it. A caller who keeps talking once nobody can come hears the line again, then the call ends as `no_colleague` | None |

## Products and loans searches current account documents (branch `fix/rag-evals`)

Products and loans searched only the lending, mortgages, savings and cards tags. The Everyday, Premier and Premier upgrade documents carry only `accounts`, so their questions could not be cited and got the refusal. The agent now also searches `accounts`.

- Upgrade: restart the agent service. No config change. Rollback restores the refusals.

## Knowledge agents ask the model below the floor on voice (branch `fix/live-round5`)

A voice caller's words that the documents cannot answer used to get the refusal from code. Goodbyes like "That is all, thank you" got it too, and the call ended by silence. Now the model sees those words with a "no passages" note and may call `end_call`. Anything else it says is checked with citations required, so the caller hears the same refusal and offer. The exception is a transfer: if the model sends the caller to front_door, front_door answers and no one offers to pass the question to the team.

- Cost: each below-floor voice turn is one model call (it was none), and the refusal comes after the model's first token.
- Chat calls keep the refusal in code. Answer records still say `refused_in_code`, so the misses report is unchanged.
- The turn after the feedback question gets the goodbye from code when the model calls no tool. A model that only asks back ("What about loans?") without searching therefore ends the call.
- A hand-back from the desk now says the `back_to_ai` line once the person leaves the room, as a lost staff line already did.
- Upgrade: restart the agent and call-state services. No config change.

## Agent CPU raised to 2.0 per replica (`AGENT_CPUS`)

Each of the two agent replicas was capped at 0.5 CPU. The agent logged its VAD up to 27 s slower than real time, which broke the call audio. The cap is now `${AGENT_CPUS:-2.0}` per replica; no overlay overrides it.

- Upgrade: recreate the agent services. Both replicas together may now take 4 CPUs.
- Rollback: set `AGENT_CPUS=0.5` in the stack's env file and recreate the agent services.
- Memory is unchanged: 1g in the base file, 2g in the demo overlay. The base 1g has a recorded OOM under an active job, so it is the next limit to watch.

## Room transcription stream off (branch `fix/room-text-stream-off`)

The agent no longer streams text into the call's LiveKit room. Before, the SDK default sent the raw, unmasked caller speech-to-text and agent text on the `lk.transcription` topic to every room subscriber: the caller's browser, a supervisor listening hidden, and staff who take over. Masked text was only ever on the console and call-state; this closes the raw copy.

- The record is unchanged: the masked call-state transcript lines.
- No console or customer screen read the room stream. The old test page (`synapse/web/index.html`) did; its handler is gone. The live e2e specs (lost-card, one-session, memory-recall, silent-mic) now read the masked transcript from the console API as supervisor (`e2e/lib/caller.mjs` `watchLines`), so they need `DEMO_ROSTER`. Not yet run live.
- Upgrade: restart the agent services. No config change.
- Check: during a call, `.venv/bin/python scripts/room_text_probe.py <call_id>` prints all zeros and exits 0.

## Short first chunk built, off until a live A/B (`SPEECH_FIRST_CHUNK_CHARS`, branch `feat/tts-streaming`)

The owner reversed the 2026-11-14 ruling that kept the three speech streaming flags off. Each flag was judged on its own evidence. Only the first-chunk flag showed a gain on a host bench, but under load (12 to 28) the rest of the sentence can synthesise slower than the head plays, leaving 1.5 to 7 s of silence after the first clause. It ships off until a live A/B at real load decides; set `SPEECH_FIRST_CHUNK_CHARS=60` to turn it on.

| Flag | What it does | Default now | Why |
|---|---|---|---|
| `SPEECH_FIRST_CHUNK_CHARS` (worker) | Cuts the first sentence of each reply once, at the first clause after half of N characters, so Kokoro starts on a short head | `0` (off; `60` after the live A/B) | Kokoro time grows with length. A 136-character first sentence took 5.9 s whole against 2.0 s for its 39-character head (median of 5, host load 12 to 19) |
| `TTS_STREAM` (tts) | Sends PCM in chunks, one per Kokoro phoneme batch | off | kokoro-onnx 0.4.7 batches at 510 phonemes, so one sentence is one batch. First batch equals whole synthesis (20, 51 and 136 characters) |
| `SPEECH_STREAM_TTS` (worker) | Asks for PCM instead of WAV on live synthesis | off | Only useful with `TTS_STREAM` |

What does not change:
- Masking. The output check releases whole checked sentences before the voice's tokenizer cuts anything. The cut never falls next to a masked value, a bracket, a number or an abbreviation (`fixed_audio.first_cut`).
- Spoken numbers. The cut never falls next to a number word, so "ending one one one one" and amounts in words stay in one request. Streamed text is never cut before a half-written word.
- Fixed lines. A sentence that is or may become a fixed line stays whole, so its cached audio is still used.
- Code read-backs (freeze, replace, dispute) keep their digits and amounts whole (`tests/test_first_chunk.py`).

Risk: a pause after the first clause on a loaded host. The rest of the sentence is synthesised while the head plays. At host load 12 the 97-character rest takes about 3.5 s against 2 s of head audio, so the caller hears about 1.5 s of silence after the clause. Before, the same time was silence ahead of the whole sentence. Synthesis was slower than real time at load 22 to 28, which leaves gaps of 4 to 7 s. Lower load shrinks the gap to nothing.

Upgrade: recreate the agent services. Rollback: set `SPEECH_FIRST_CHUNK_CHARS=0`.

This does not reach the 1.5 s first-audio target alone. In live turn metrics `first_audio_s` follows the model's first token (`llm_node_ttft` 1.7 to 4.5 s, with the 4.5 s model-trouble deadline often hit). Text-to-speech adds its time on top.

## Repeat-caller offer (`SYNAPSE_MEMORY_OFFER`, off by default)

With `SYNAPSE_MEMORY_OFFER=1` on the worker, a caller who has just verified (recall tier) hears one fixed line, once per call, when the newest earlier call is open or dropped with one pending freeze or replace item: "Last time we were part way through freezing your debit card. Are you calling about that, or something else?" Only that code-written item is used, never memory facts. A plain yes only adds a hint: the normal read-back and yes still run. Anything else drops it. `SYNAPSE_MEMORY_OFFER_DAYS` (default 7) is the age limit.

| What | Change |
|---|---|
| New route | `POST /calls/{id}/memory_offer` (worker only) writes `memory_offer_made`, then `memory_offer_accepted`, `_declined` or `_ignored`, with the item as a closed code (`freeze_debit_card`) as the reason. No row if the call ends before the caller answers. |
| Call page | A `Memory` fact on the call detail shows counts only ("3 facts used, 1 open item"), from new `recalled_facts` and `recalled_open` on the call record. They survive the end of the call. Old rows show no line. |
| Rollback | Unset the flag. The extra record fields default to 0. |

## Audit traceability fields (branch `audit-traceability`)

Call-state's `audit.jsonl` rows gain fields. Existing fields are unchanged, so old readers keep working.

| Row | New fields |
|---|---|
| Staff step (`staff.*`, console `/api/agent`) | `staff_id` (stable id), `staff_user` (sign-in name), `staff_role`, and `call_id` for accept, transfer and hand-back (looked up from the escalation). The chain row names the staff id and role on every staff route |
| Console audit row (agent desk, reviews, studio) | `role` |
| Any row a worker request writes | `acting_agent` (the specialist active then; `agent` stays the certificate name), `prompt` (`agent/vNNN`), `prompt_sha256`, `system_sha256`, `flow_version` (`name@vNNN`) |
| `guard_flag` lock | `rules` (closed guard rule ids), `policy_sha256` |
| `tool_refused` (new) | worker-made refusal, reason `call locked`, `turn` |

`audit.jsonl` is now created mode 0600, and an existing file is set to 0600 at start. Customer ids are still written in clear. The worker does not send `rules`, `refused` or `turn` until its guard-flag call is updated.

## Studio bundle reaches callers (branch `feat/studio-wiring`)

A live studio flow, binding or agent now reaches new calls within seconds. Not verified on a live stack.

### Upgrade

| What | Effect | Action |
|---|---|---|
| Image | `/published` is created owned by `app` in the image | Rebuild the app image |
| Volume | New named volume `studio-published`: read-write in studio, read-only in call-state. Derived data, not backed up | None. It is in `SYNAPSE_VOLUMES` |
| Bundle key ring | `.secrets/studio/bundle-keys/k0001.key` (folder 700, file 600) is made on every `stack.sh up`, `down` and `logs`. Both services refuse to start if it equals the audit key folder | Run `scripts/stack.sh up`, then `scripts/stack.sh secrets-check` |
| Studio | Publishes the bundle after each committed operation and every 5 s. A publish failure is logged and never undoes the operation | Recreate studio and call-state together |
| Call-state | Reads the bundle (checks MAC and hashes) and serves studio lines. With no verified bundle it serves `flows/` alone | None |
| Line ids | A studio binding never shadows a `flows/` line id | Pick a free id for a new studio line |
| Kill switch | Every studio line becomes unavailable (503) within about 1 s. `flows/` lines stay up | None |
| Rotation | `scripts/stack.sh rotate-bundle-key` adds `k0002`. No recreate | Delete the old key only after a bundle signed by the new key is current |
| Worker | Rebuilds studio agents from the pinned record only. Some tools (`search_knowledge`, `check_verification`) are refused | None |
| Known limit | Grant `max_calls`, guardrail profiles, narrowing policies and quarantine are not enforced at run time. The console shows no bundle status | None |

### Rollback

Redeploy the previous call-state, studio and worker images together. Studio versions stay promoted but no caller hears them. The `studio-published` volume and the key folder are ignored by the previous build, so leave them in place.

## Studio lifecycle and Workflows (branch `feat/studio-complete`)

Studio objects move by a gated promotion. A second person is not required.

### Upgrade

| What | Effect | Action |
|---|---|---|
| Studio store | Migration v9 adds the table `studio_env` (the test pointer) at start | None. Back up `studio.db` first as usual |
| Studio routes | `/internal/studio/v1/blocks/...` lifecycle routes and `GET`/`PUT /kill-switch`. Rule P54 loses its four-eyes conditions; new rule P57R (`studio.rollback`). The policy hash changes | Rebuild and restart the studio and the console together |
| Activation | No approval or shell co-sign is needed. Promote to live needs the version in test, a passed and current gate, and step-up. `scripts/studio.sh cosign` still records a signature | `STUDIO_OWNER_OS_USER` is needed only for the optional co-sign |
| Console | New `/api/studio/...` proxy, `POST /api/studio/stepup` (password re-check), actions `studio.read`, `studio.build`, `studio.promote`, `studio.disable`, `studio.stepup`, and a Workflows page | None |
| Console tools | The author check is removed: the same admin may approve, canary and activate their own tool | Scripts that used a second admin keep working |
| Known limit | The studio bundle did not reach call-state (fixed by the entry above this one). The gate runs no model evals | None |

### Rollback

Redeploy the previous studio and console images together. The `studio_env` table stays and the previous build ignores it. Versions promoted without approvals stay active. The old build would refuse new activations until they are approved.

## Chat room life and chat job end (branch `fix/sources-answers`)

A chat's job ends within seconds of the call ending, and its room lives as long as the chat.

### Upgrade

| What | Effect | Action |
|---|---|---|
| `GET /calls/{id}/chat/inbound` | Answers 409 for an ended call, and a parked poll returns at the end | Deploy call-state and the agent worker together. An old worker retries the 409 once a second until its room closes |
| Chat rooms | Call-state creates each chat room with a 7200 s empty timeout before the dispatch. It deletes the room of a `chat` or `chat+voice` call at the end, which also ends a voice leg still connected. Voice rooms are unchanged | None. The LiveKit API key already allows room create and delete |
| Ended chat's inbound poll | Returns the rows stored before the end first, then 409 | None |
| Known issue | On a `chat+voice` call, a typed message after 10 minutes without one ends the call (chat idle). The room delete now cuts the voice leg at once | None. The fix skips the idle lapse while a voice leg is joined |
| Customer Sources | Each cited document is listed once. Chat answers no longer end with a "Sources:" line of headings | None |

### Rollback

Redeploy the previous call-state and worker images together. Nothing is stored differently. A chat room created before the rollback is deleted at its call's end or closes at its timeout.

## My calls (branch `feat/gaps-final`)

`/desk/calls` is a real page: the signed-in agent's or supervisor's own handled calls.

### Upgrade

| What | Effect | Action |
|---|---|---|
| New call-state route | `GET /staff/escalations/handled`, console identity only (rule P4D). The policy hash changes | Rebuild and restart call-state, the console and every service that checks the policy hash together |
| New console route | `GET /api/agent/calls` (`desk.handle`), 20 reads a minute per session, first view audited | None |
| Navigation | Supervisors now see My calls | None |

### Rollback

Redeploy the previous images together. Nothing is stored differently.

## Tools separation of duties (branch `feat/gaps-final`)

A tool's author can no longer approve, canary or activate it.

### Upgrade

| What | Effect | Action |
|---|---|---|
| Tool lifecycle | `POST /api/tools/{name}/approve`, `/canary`, `/activate` and `PUT /api/tools/{name}/canary` (the share) answer 403 `separation_of_duties` to the tool's author, with an audit row `refused` `own_tool_move`. Tools drafted before the upgrade keep their author | Make sure a second admin exists before moving a custom tool. Scripts that draft and move a tool with one login now fail on the first step |
| Tools list | Each row has `yours` (boolean) | None |

### Rollback

Redeploy the previous console image. Nothing is stored differently.

## Flow editor demo fixes (branch `feat/demo-j7`)

Owner ruling 2026-11-23: a test call is a real call through the flow's real tools.

### Upgrade

| What | Effect | Action |
|---|---|---|
| Test calls | `sim.run` (the Caller simulator and `/api/sim/*`) is held only by admin and superuser, the roles that may draft flows. Agents and supervisors lose the Caller simulator page and get 403 `forbidden` on `/api/sim/*` | Tell supervisors and agents who used the simulator; an admin places test calls now |
| Real-call warning | Every new test call in the Caller simulator asks first ("Place a real test call?"). It is a UI step only, not a server check: the server gate is `sim.run`. Switching a chat to a voice leg is the same, already confirmed call and does not ask again | None |
| Added steps | The flow editor names an added step `say_1`, not `say-1`, so a flow with an added step can be saved | Rebuild the console image |

### Rollback

Redeploy the previous console image. Nothing is stored differently.

## OpenTelemetry for operators (branch `feat/otel`, issue #3)

Every service sends allow-listed spans, metrics and logs to a new `otel-collector`. Langfuse is unchanged. Runbook: `docs/runbooks/observability.md`.

### Upgrade

| What | Effect | Action |
|---|---|---|
| Two new services, off by default | `otel-collector` (0.25 CPU, 256m) and `jaeger` (0.25 CPU, 384m), offline network only, compose profile `otel`. The services' collector address is in `deploy/compose.otel.yaml`. `stack.sh up` layers neither: no service exports. | The owner sets `approved = true` on the `otel-collector` and `jaeger` entries in `deploy/manifest.toml`, then runs `scripts/stack.sh otel` (`up` with `STACK_OTEL=1`). It refuses while either is unapproved; nothing else is blocked. |
| Published ports | 127.0.0.1:8889 (Prometheus scrape), 127.0.0.1:16687 (Jaeger UI) | Point the operators' Prometheus at 8889 |
| Log folder | `results/stack/otel`, made by `stack.sh otel` | None |
| Langfuse request spans | A 5xx or exception now has status ERROR (no description) | None |
| Off switch | `stack.sh up` without `STACK_OTEL=1` | None |

## Backlog wave 1 (branch `feat/backlog-1`)

### Upgrade

| What | Effect | Action |
|---|---|---|
| Supervisor role (0098) | Supervisors gain `calls.take_over` and `desk.handle`. They see Desk in the nav and can take over a live call. A supervisor who sets Ready gets offers like an agent. | Tell supervisors. |
| Late wrap-up save (0090) | A wrap-up saved after it ran out records the disposition once. Call-state adds the `presence.wrapup_expired` column at start. | None. See Rollback. |
| Customer chat person state (0091) | The customer chat says a person is coming, has joined or has left. It names no agent and no queue position. Call-state adds the index `esc_call_id` at start. | None. |
| Chat refusals (0092) | A chat line is refused (422 `pin_or_card`) only for a plausible secret. Ordinary numbers pass and stay masked. | None. |
| Team tiles (0093) | The tiles show last hour and today (UTC). Call-state adds the index `esc_queued_at` at start. | None. |
| `calls.watch` audit rows (0094) | A live call page writes one row per console session and call, not one per 30 s poll. | Update reports that count these rows. |
| Phone-menu keypad (0095) | Removed from the customer page. Nothing read the keys. | None. |
| Caller room token (0096) | A voice caller gets a fresh token on every join, so a rejoin after 600 s works. | None. |
| Per-peer caps (0097) | New `MAX_CALLS_PER_PEER`, `ESCALATIONS_PER_PEER_HOUR` and `ESCALATIONS_GLOBAL_HOUR` (3, 10 and 120; the demo layer sets 12 and 60 per peer). Every escalation trigger counts, nothing is exempt. A refused escalation gets a fixed line that says the caller can start a chat or call back later, not a queue. `stack.sh` with `STACK_DEMO=1` makes `.secrets/demo/customer_peer_token`. | Recreate `callstate` and `customer` together, so both read the token. |
| Separation of duties (0081) | A supervisor cannot unlock a customer whose call they handled, nor score a call they handled. A call is the customer's when it was verified as them or typed their id and missed, so the supervisor who helped a caller after three wrong PINs is bound too. Call-state adds two tables at start: `escalation_owners` (and two indexes), filled from today's owners, and `call_tries` (call id, customer id; existing ids only). A forget, a deleted call and the chat retention window remove `call_tries` rows. No column changes. The console names its supervisor on an unlock. | Deploy `console` and `callstate` together: an older console's unlock gets 400, and an older call-state sends no `handled_by`, so no call can be scored. Both tables can stay on rollback; the previous build ignores them. A rollback stops new `call_tries` and history rows, so calls handled meanwhile bind less after a roll forward. |

### Rollback

The previous build writes 13 positional values to `presence`. The table now has 14, so every presence write fails. Checked: the previous build's store fails on a database this build made, and works after the step below.

With call-state stopped, drop the column from `STATE_DB` (the flow-fixes rollback below says where it is):

```sh
sqlite3 <STATE_DB> 'ALTER TABLE presence DROP COLUMN wrapup_expired;'
```

The `esc_queued_at` and `esc_call_id` indexes can stay.

## Document topics and new editions (branch `feat/backlog-k`)

An upload may carry topics from the closed tag set, so the products and loans agent can find it. Approving a draft may name an approved upload it replaces: that one is withdrawn in the same step.

### Upgrade

| What | Effect | Action |
|---|---|---|
| Deploy order | An older knowledge service refuses the new `tags` and `supersedes` fields as an invalid request. An older console drops the new answer fields. | Deploy `knowledge` before `console`. |
| Startup recovery | `recover()` now runs before the startup index and may finish a half-done edition (moves the old file to `withdrawn/`, logs `document edition finished at startup`). | None. |
| Withdrawal sidecar | A sidecar written by an edition carries `superseded_by`. Older code ignores the key. | None. Back up `withdrawn/` with `approved/`. |

### Rollback

Roll back the console first, then knowledge. Documents already tagged or replaced stay as they are: an older service loads tags from front matter, and replaced documents stay withdrawn.

## Memory v1: episodes and facts, Mem0 behind our gate (branch `feat/memory`)

After each call the memory service keeps an episode (intent, done, pending, outcome, summary) and the agent worker proposes facts about the verified customer. Mem0 stores and searches the facts; the memory service decides what lands. Runbook: `docs/runbooks/memory.md`.

### Upgrade

| What | Effect | Action |
|---|---|---|
| New tables in `memory.db` | `episodes`, `fact_map`, `jobs`, `erased` are created at first start. Existing rows are untouched. | None. |
| New files beside `memory.db` | `mem0/` under the memory volume: Mem0's `history.db`, `config.json`, and Qdrant's `qdrant/` folder. Created on the first fact, not at start. | Back up and restore `mem0/` with `memory.db`, never one without the other (the startup reconcile deletes points no map row names). |
| protobuf 6.33.6 | The app image moves from protobuf 7.36.2 to 6.33.6 for Mem0. The tts image is unchanged. | Rebuild the image. Before rollout: one live browser call with its Langfuse trace, and the mTLS stack healthy. |
| Memory container cap | `mem_limit` 512m to 1g: Mem0 and the embedder measured 454-457 MB on the host. | None. Check RSS under the cgroup after the first calls (runbook). |
| Embedder mount | `../models/bge-small-en-v1.5` mounted read-only into `memory` (`MEMORY_MODEL_DIR`), as `knowledge` has it. Never fetched at run time (`HF_HUB_OFFLINE=1`). | `scripts/fetch_models.py` before the first start, if `models/` is missing. |
| Job token secret | New file secret `memory_job_token` (`MEMORY_JOB_TOKEN_FILE`), read by `memory` and `agent`. Missing or under 32 characters: the job routes answer 503 and no facts are made; calls are unaffected. | `scripts/stack.sh ensure-secrets` (and `up`) creates it: `MEMORY_JOB_TOKEN=memory/job_token` in `SECRET_FILES`, under `SECRETS_DIR`. Read through `secret_from_env`: a plain `MEMORY_JOB_TOKEN` is refused under `SYNAPSE_REQUIRE_SECRET_FILES=1` (the routes answer 503, nothing crashes). |
| New provider role | `memory.extract` in `deploy/providers.toml` (agent mode, 20 s, 1 retry): one model call per ended call, off every call path. | None. If the registry refuses the role at start, the extractor logs `memory extraction off: role memory.extract refused` and jobs stay queued; calls are unaffected (only the front door's voice role stops a worker). |
| Telemetry | `MEM0_TELEMETRY=False` is set by compose and enforced in code: the service refuses to start if Mem0's flag is on. The network stays `offline`. | None. |
| Retention sweep | At startup and every 24 hours: facts 90 days past their last write are deleted, one audit row `memory.retention {count}`. The erasure tombstone is never swept. | None. |

### Rollback

The previous build ignores the four new tables and the `mem0/` folder. Facts made on this build stay on disk, unserved, until this build runs again or the folder is deleted. To roll back and drop them: stop `memory`, delete `<memory volume>/mem0/`, then `sqlite3 <MEMORY_DB> "DELETE FROM fact_map; DELETE FROM jobs; VACUUM"`. Keep `erased`: it stops a restored job writing an erased customer back.

## Secure delete for forgotten text (branch `fix/memory-secure-delete`)

A forget answered 200 and left zero rows, but the deleted text was still readable in `memory.db`: SQLite left it on freed pages and FTS5 in its index segments. Deletes now zero the text.

### Upgrade

| What | Effect | Action |
|---|---|---|
| Memory first start | One time: the FTS5 `secure-delete` option, FTS5 `rebuild`, then `VACUUM` of `memory.db` (`MEMORY_DB`). It runs before the routes serve, so the start is slower by about the time to copy the file. It needs free disk about the size of the file. It logs `memory store cleared: <pages> ...` (counts only) and writes `meta.freed_text_cleared`, so later starts skip it. | None. If the log says `memory store clear not done (...)` on every start, clear the store by hand. |
| SQLite version | The FTS5 `secure-delete` option needs SQLite 3.42 or later. Checked on the host (3.53, 3.54). Not checked in the image (`python:3.14-slim-trixie`). | Before rollout: `podman run --rm <image> python -c 'import sqlite3; print(sqlite3.sqlite_version)'` must print 3.42 or later. |
| Call-state database | `state.db` turns on `secure_delete` when it opens, not first at the daily chat purge. Deletes and blanking updates (a forget's summary blank, the escalation directive purge) now zero their text even before any purge has run. | None. Text freed before the upgrade can stay on free pages. To clear it: with call-state stopped, `sqlite3 <STATE_DB> VACUUM`. |
| Knowledge answer log | `answers.db` deletes with `secure_delete`, so the 90-day purge zeroes the question and spoken text. | None. Text from purges before the upgrade: with the knowledge service stopped, `sqlite3 <KNOWLEDGE_DB> VACUUM`. |

### Rollback

The previous build opens the new `memory.db` unchanged and ignores the `meta` table. The FTS5 option is stored in the database, so it stays on. The previous build does not set `secure_delete`, so its forgets leave text on freed pages again. Back on this build, the marker skips the clear: delete the `meta` row (`sqlite3 <MEMORY_DB> "DELETE FROM meta WHERE key='freed_text_cleared'"`) before starting it.

## Flow fixes (branch `fix/flow-fixes`)

### Upgrade

| What | Effect | Action |
|---|---|---|
| Person turns typed before the upgrade | The upgrade marks every existing directive row delivered, so a person's chat reply that was not yet on screen is never shown. A person turn with no recorded author is refused as not current. | Tell agents on live chats to resend their last reply. |
| PIN locks re-stamped | A customer with wrong PINs from before `pin_failure_at` existed has the count stamped with the upgrade time. An old keypad lock ends 24 hours (`PIN_LOCK_DECAY`) after the upgrade, not after the last wrong PIN. | None. Unlock early with the console's PIN unlock. |
| `dob_failure_log` | A date-of-birth miss for a typed id no customer has is stored with `customer_id` NULL. The upgrade blanks such ids in existing rows too; the rows still count. The typed text is never kept. | Reports that group by `customer_id` see these rows as NULL. |
| `forget_me` audit reason | Was `memory=<n> voiceprint=<bool>`. Now `forgotten: memory and voiceprint`, `forgotten: memory`, `forgotten: voiceprint` or `forgotten: nothing held`. | Update any log search on the old text. |
| Transfer targets | A queue is staffed only by someone else who is Ready, has a desk page open and has the queue's skills. The desk shows "Nobody ready" otherwise. | None. |
| Demo voiceprint key | `scripts/stack.sh` with `STACK_DEMO=1` moves `.secrets/demo/voiceprint/key` to `.secrets/demo/voiceprint-key/key`. Two different keys stop the script. | See `demos/reseed-demo-callers.md`. |

### Rollback

The upgrade adds two columns to the `presence` table in call-state's database (`left_at`, `left_page`: 13 columns, was 11). The previous build writes 11 values, so every presence write fails after a rollback: agents cannot change status and heartbeats fail.

Before starting the previous build, with call-state stopped, drop them from the database file (`STATE_DB`: `/state/state.db` in the `callstate_state` volume on the stack, `results/state.db` by default elsewhere):

```sh
sqlite3 <STATE_DB> 'ALTER TABLE presence DROP COLUMN left_page; ALTER TABLE presence DROP COLUMN left_at;'
```

`DROP COLUMN` needs SQLite 3.35 or later. Checked: on a database the new build created, after this step the previous build's store writes presence and directives. The `directives` columns (`taken`, `author`) can stay: the previous build names its columns on every write.

### Known follow-ups

- Takeover: done. The route sets the taker's name and team; the team view lists such rows to admins only.
