# Backup, counts only: do it by hand

These steps take one backup and check that it shows names and counts, never data. All in a terminal in the main checkout, with the stack up. No Langfuse dump.

## Before you start

- `scripts/stack.sh status` reports every service healthy.
- Use a scratch folder so no real backup is pruned: `export BACKUP_ROOT=$HOME/synapse-run/pl15-backups`.

## Steps

1. Run `scripts/backup.sh`. Expect one line per store (`memory ok`, `callstate-state ok`, and so on; `tools-audit` and `retrieval` may read `absent`), then `audit callstate ok`, `audit studio ok`, and `backup ok: <folder>`. The exit code is 0.
2. Run `cat <folder>/manifest.json`. Expect `"status":"ok"`, a status for each store and audit log, and `"langfuse":"skipped"`.
3. Count files per store: `cd <folder> && find . -type f | sed 's|^\./||; s|/[^/]*$||' | sort | uniq -c`. Expect at least 6 stores with files.
4. Run `ls -A <folder>` and `stat -f '%Sp  %N' <folder> <folder>/manifest.json`. Expect `drwx------` and no `.secrets`, `.pki` or `.env`.

## Reset

A backup holds personal data, including text of erased customers until it is pruned. Delete the scratch folder when you are done: `rm -rf "$BACKUP_ROOT"`.
