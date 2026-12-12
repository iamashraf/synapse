# Backup and restore

How to run the nightly backup, and how to restore a store without bringing back an erased customer.

## Run a backup

```sh
scripts/backup.sh                      # all stores, into results/backups/<UTC stamp>/
BACKUP_LANGFUSE=1 scripts/backup.sh    # also pg_dump Langfuse (shared with sibling project: tell them first)
```

It prints one line per store (`ok`, `missing`, `failed` or `absent` for a demo-only volume) and exits 1 if any store failed or an audit chain is `broken`, `missing` or `no_keys` (the backup is still kept). A second run while one is going exits 3. After a crash, remove `results/backups/.lock` once no run is going.

| Variable | Default | Meaning |
|---|---|---|
| `BACKUP_ROOT` | `results/backups` | where backups go (0700) |
| `BACKUP_KEEP` | `7` | good backups kept, plus at most as many failed runs newer than the oldest of them; erased data stays in these until they are pruned |
| `BACKUP_LANGFUSE` | `0` | `1` adds `langfuse/postgres.dump` |
| `APP_IMAGE` | `localhost/synapse-app:latest` | the image the throwaway snapshot containers run |

## Schedule it nightly

A launchd job, not loaded by any script. Write it to `~/Library/LaunchAgents/local.synapse.backup.plist`, set the checkout path, then `launchctl load` it.

```xml
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>local.synapse.backup</string>
  <key>ProgramArguments</key><array><string>/bin/sh</string><string>CHECKOUT/scripts/backup.sh</string></array>
  <key>StartCalendarInterval</key><dict><key>Hour</key><integer>2</integer><key>Minute</key><integer>30</integer></dict>
  <key>StandardOutPath</key><string>CHECKOUT/results/backups/backup.log</string>
  <key>StandardErrorPath</key><string>CHECKOUT/results/backups/backup.log</string>
</dict></plist>
```

Check it ran: the newest `results/backups/<stamp>/manifest.json` shows `"status":"ok"`.

## Restore

On a Postgres store, give `scripts/callstate_pg.sh restore` the dump in the staging folder, not the one in the backup. The staging folder holds `callstate-pg/reapply.sql`, which re-applies voice erasures made since the backup.

The restore script writes a staging folder only. Steps 3 to 5 change the live stack. They are MANUAL steps: the owner approves each one first, and no script runs them. The podman machine is shared, so the additive-only rule applies.

1. Take a fresh backup of what is left: `scripts/backup.sh`. It carries the newest ledger and voice erasures, even if some stores failed.
2. Stage the backup you want, with the live memory ledger when it still exists:

   ```sh
   .venv/bin/python scripts/backup_store.py restore results/backups/<stamp> /tmp/synapse-restore \
     --ledger results/stack/memory/audit --ledger results/stack/memory/audit.jsonl --ledger results/stack/memory/memory.db
   ```

   It builds `<staging>.partial` and renames it when every step passed; a `.partial` left behind is a failed restore, delete it. It prints counts: `erasures`, `memory_rows_removed`, `facts_removed`, `consent_rows_removed`. Pass each live ledger that still opens. It refuses with no erasure source newer than the backup. `--no-newer-source` accepts that a forget made since may come back.
3. MANUAL, owner approval first. Stop only the service whose store you replace: `podman stop synapse-<service>-1`. Never `down`, `rm` or prune.
4. MANUAL, owner approval first. Copy the staged store into place:
   Replace the folder's contents, never copy over them: a leftover `-wal` or `-journal` file, at any depth (`mem0/` has its own), would roll the restored file back.
   - Host folders (`memory`, `callstate-data`): move `results/stack/<folder>` aside, then copy the staged folder in its place. `memory.db` and `mem0/` go together (`docs/runbooks/memory.md`).
   - Volumes: `podman run --rm --network none -v synapse_<volume>:/dst -v /tmp/synapse-restore/<store>:/src:ro localhost/synapse-app:latest sh -c 'find /dst -mindepth 1 -delete && cp -a /src/. /dst/'`. This deletes the live volume's contents; step 1's fresh backup is the only copy of them.
   - Safer, if approved: fill a new volume (`podman volume create synapse_<volume>-restored`, then the same copy without the delete) and point the service at it. The compose file names its volumes, so this needs a compose change first.
5. MANUAL, owner approval first. Start it again: `scripts/stack.sh recreate <service>`.
6. Delete the staging folder. `rm` does not erase disk blocks, so keep staging on an encrypted disk.

Never put an older audit chain (`callstate-audit`, `studio-audit`, `tools-audit`) over a live one. Restore a chain only when the live one is lost.

## What a backup does not hold

- `.secrets`, `.secrets/audit` and `.pki` (credentials, audit keys, certificates). A bare restore needs them from your own escrow.
- Voiceprint templates (the sealed store is under `.secrets/demo`).
- Langfuse ClickHouse and MinIO (traces and media).
- Console sessions: everyone signs in again after a restore.
