# Release notes

Changes an operator must know before upgrading or rolling back. Each entry says what changes at upgrade and what to do.

## Backlog wave 1 (branch `feat/backlog-1`)

### Upgrade

| What | Effect | Action |
|---|---|---|
| Supervisor role ([0098](decisions/0098-supervisor-take-over.md)) | Supervisors gain `calls.take_over` and `desk.handle`. They see Desk in the nav and can take over a live call. A supervisor who sets Ready gets offers like an agent. | Tell supervisors. |
| Late wrap-up save ([0090](decisions/0090-late-wrap-up-save.md)) | A wrap-up saved after it ran out records the disposition once. Call-state adds the `presence.wrapup_expired` column at start. | None. See Rollback. |
| Customer chat person state ([0091](decisions/0091-customer-chat-person-state.md)) | The customer chat says a person is coming, has joined or has left. It names no agent and no queue position. Call-state adds the index `esc_call_id` at start. | None. |
| Chat refusals ([0092](decisions/0092-chat-refuses-plausible-secrets-only.md)) | A chat line is refused (422 `pin_or_card`) only for a plausible secret. Ordinary numbers pass and stay masked. | None. |
| Team tiles ([0093](decisions/0093-team-tile-windows.md)) | The tiles show last hour and today (UTC). Call-state adds the index `esc_queued_at` at start. | None. |
| `calls.watch` audit rows ([0094](decisions/0094-watch-audit-once-per-session.md)) | A live call page writes one row per console session and call, not one per 30 s poll. | Update reports that count these rows. |
| Phone-menu keypad ([0095](decisions/0095-no-phone-menu-keypad.md)) | Removed from the customer page. Nothing read the keys. | None. |
| Caller room token ([0096](decisions/0096-caller-token-refresh.md)) | A voice caller gets a fresh token on every join, so a rejoin after 600 s works. | None. |
| Per-peer caps ([0097](decisions/0097-per-peer-call-and-escalation-caps.md)) | New `MAX_CALLS_PER_PEER`, `ESCALATIONS_PER_PEER_HOUR` and `ESCALATIONS_GLOBAL_HOUR` (3, 10 and 120; the demo layer sets 12 and 60 per peer). Every escalation trigger counts, nothing is exempt. A refused escalation gets a fixed line that says the caller can start a chat or call back later, not a queue. `stack.sh` with `STACK_DEMO=1` makes `.secrets/demo/customer_peer_token`. | Recreate `callstate` and `customer` together, so both read the token. |
| Separation of duties ([0081](decisions/0081-lock-recovery.md)) | A supervisor cannot unlock a customer whose call they handled, nor score a call they handled. A call is the customer's when it was verified as them or typed their id and missed, so the supervisor who helped a caller after three wrong PINs is bound too. Call-state adds two tables at start: `escalation_owners` (and two indexes), filled from today's owners, and `call_tries` (call id, customer id; existing ids only). No column changes. The console names its supervisor on an unlock. | Deploy `console` and `callstate` together: an older console's unlock gets 400, and an older call-state sends no `handled_by`, so no call can be scored. Both tables can stay on rollback; the previous build ignores them. A rollback stops new `call_tries` and history rows, so calls handled meanwhile bind less after a roll forward. |

### Rollback

The previous build writes 13 positional values to `presence`. The table now has 14, so every presence write fails. Checked: the previous build's store fails on a database this build made, and works after the step below.

With call-state stopped, drop the column from `STATE_DB` (the flow-fixes rollback below says where it is):

```sh
sqlite3 <STATE_DB> 'ALTER TABLE presence DROP COLUMN wrapup_expired;'
```

The `esc_queued_at` and `esc_call_id` indexes can stay.

## Secure delete for forgotten text (branch `fix/memory-secure-delete`)

A forget answered 200 and left zero rows, but the deleted text was still readable in `memory.db`: SQLite left it on freed pages and FTS5 in its index segments. Deletes now zero the text (ADR 0076).

### Upgrade

| What | Effect | Action |
|---|---|---|
| Memory first start | One time: the FTS5 `secure-delete` option, FTS5 `rebuild`, then `VACUUM` of `memory.db` (`MEMORY_DB`). It runs before the routes serve, so the start is slower by about the time to copy the file. It needs free disk about the size of the file. It logs `memory store cleared: <pages> ...` (counts only) and writes `meta.freed_text_cleared`, so later starts skip it. | None. If the log says `memory store clear not done (...)` on every start, see the ADR 0076 limits for the manual step. |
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

- Takeover: done ([ADR 0098](decisions/0098-supervisor-take-over.md)). The route sets the taker's name and team; the team view lists such rows to admins only.
