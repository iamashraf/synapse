# Backup, counts only

> Status: not recorded. The spec and narration are written; no live take or dry run has run. Times are filled in after the first accepted take.

The nightly backup copies every store and prints only names and statuses. The terminal shows that it ran, that each store and each audit log is ok, and that no credential went in. One seat (operator), about 45 seconds, 11 narrated lines.

## What it shows

| Screen | Command | What the screen proves |
|---|---|---|
| 1 | `scripts/backup.sh` | One line per store (`ok`, `absent`), the two audit chains checked, the new folder named. No content. |
| 2 | `cat <new folder>/manifest.json` | Time, a status per store and audit log, `"langfuse":"skipped"` |
| 3 | `find <new folder> -type f`, counted by store | File counts per store, never a file's content |
| 4 | `ls -A` and `stat` on the folder | Mode 700; no `.secrets`, `.pki` or `.env` inside |

The spec refuses to record when the script exits non-zero, when any line is not `<store> ok|absent`, `audit <log> ok` or `backup ok`, when fewer than 6 stores hold files, or when the folder holds a credential folder.

## What it does not show

- A restore ([runbook](../../docs/runbooks/backup-restore.md)).
- The Langfuse dump (`BACKUP_LANGFUSE=1`). Langfuse is shared with sibling project, so this take skips it.
- The launchd schedule, and pruning (`BACKUP_KEEP`).
- Per-store row counts. The script prints statuses; the counts are files per store. Current product, checked against `scripts/backup.sh`.

## Seats and logins

One seat, the operator, in a terminal drawn as a plain page. No console login and no customer page.

## Prerequisites

- The live stack is up (the script reads its volumes and `results/stack/memory`).
- `DEMO_REPO` names the checkout that holds `results/stack` and `.secrets` (the main checkout). From a worktree the script reports `missing` stores, and the spec refuses.
- `DEMO_OUT` is a folder podman can mount (the default `results/demo-out` is). The scratch backup lands in `$DEMO_OUT/backup-counts-only/backups`.
- Clips made: `scripts/demo_narration.sh backup-counts-only`.

## State it changes, and clean up

| Change | Lasts | Clean up |
|---|---|---|
| One backup folder in a scratch `BACKUP_ROOT` | Until the spec ends | The spec deletes it (a backup holds personal data). It never touches `results/backups` |
| Read-only throwaway containers, gone when they exit | None | None |

No container is stopped, removed or recreated.

## Owner steps

None. No credit is spent and no one else's data is read.

## Reproduce

```sh
export DEMO_OUT=$HOME/synapse-run/demo-out DEMO_REPO=$HOME/github_space/synapse
scripts/demo_narration.sh backup-counts-only
cd e2e && DEMO_CONFIRM=1 npx playwright test -c demo/playwright.config.mjs --headed demo/backup-counts-only.spec.mjs
cd .. && node scripts/demo_narrated_mux.mjs $DEMO_OUT/backup-counts-only $DEMO_OUT/backup-counts-only/operator.webm demos/backup-counts-only/backup-counts-only-demo.mp4
python3 scripts/check_demo_assets.py
```

Dry run: `DEMO_FIXTURES=1` (no command runs, nothing is read).

## Demo data

Synapse Bank and its customers are fictional. The screens show store names, statuses and file counts only. Hex ids are cut to their last 4 characters.

## Chapters

| Time | Chapter |
|---|---|
| tbd | The backup runs |
| tbd | The manifest and the counts |
| tbd | Private, no credentials |

## Takes

| Run | Result |
|---|---|
| - | Not recorded yet |

## Before recording

- UNVERIFIED: every store reads `ok`. A stopped stack or a missing demo volume makes the spec refuse.
- UNVERIFIED: macOS `stat -f` and `find | sed | uniq -c` output fits the screen (330 px).
- UNVERIFIED: podman can mount `$DEMO_OUT` (a path under the home folder is shared with the podman machine).
