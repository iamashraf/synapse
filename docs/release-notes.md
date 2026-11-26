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
| Per-peer caps ([0097](decisions/0097-per-peer-call-and-escalation-caps.md)) | New `MAX_CALLS_PER_PEER` and `ESCALATIONS_PER_PEER_HOUR` (3 and 3; the demo layer sets 12 and 60). A refused escalation gets a fixed line, not a queue. `stack.sh` with `STACK_DEMO=1` makes `.secrets/demo/customer_peer_token`. | Recreate `callstate` and `customer` together, so both read the token. |

### Rollback

The previous build writes 13 positional values to `presence`. The table now has 14, so every presence write fails. Checked: the previous build's store fails on a database this build made, and works after the step below.

With call-state stopped, drop the column from `STATE_DB` (the flow-fixes rollback below says where it is):

```sh
sqlite3 <STATE_DB> 'ALTER TABLE presence DROP COLUMN wrapup_expired;'
```

The `esc_queued_at` and `esc_call_id` indexes can stay.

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
