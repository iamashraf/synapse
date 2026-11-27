# Backup and restore

How to run the nightly backup, and how to restore a store without bringing back an erased customer. The design is in `docs/decisions/0120-backups-and-restore.md`.

## Run a backup

```sh
scripts/backup.sh                      # all stores, into results/backups/<UTC stamp>/
BACKUP_LANGFUSE=1 scripts/backup.sh    # also pg_dump Langfuse (shared with sibling project: tell them first)
```

It prints one line per store (`ok`, `missing`, `failed` or `absent` for a demo-only volume) and exits 1 if any store failed.

| Variable | Default | Meaning |
|---|---|---|
| `BACKUP_ROOT` | `results/backups` | where backups go (0700) |
| `BACKUP_KEEP` | `7` | backups kept; also how long erased text can stay in one |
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

The operations check raises `backup_stale` when the newest backup is over 26 hours old.

## Restore

The restore writes a staging folder only. Putting it in place is a manual step with the services stopped.

1. Take a fresh backup of what is left: `scripts/backup.sh`. It carries the newest ledger and voice erasures, even if some stores failed.
2. Stage the backup you want, with the live memory ledger when it still exists:

   ```sh
   .venv/bin/python scripts/backup_store.py restore results/backups/<stamp> /tmp/synapse-restore \
     --ledger results/stack/memory/audit.jsonl --ledger results/stack/memory/memory.db
   ```

   It prints counts: `erasures`, `memory_rows_removed`, `facts_removed`, `consent_rows_removed`. Pass each live ledger that still opens. It refuses with no erasure source newer than the backup. `--no-newer-source` accepts that a forget made since may come back.
3. Stop only the service whose store you replace: `podman stop synapse-<service>-1`. Never `down` or prune: the machine is shared.
4. Copy the staged store into place:
   - Host folders (`memory`, `callstate-data`): copy into `results/stack/<folder>/`. Copy `memory.db` and `mem0/` together (`docs/runbooks/memory.md`).
   - Volumes: `podman run --rm --network none -v synapse_<volume>:/dst -v /tmp/synapse-restore/<store>:/src:ro localhost/synapse-app:latest sh -c 'rm -f /dst/*-wal /dst/*-shm /dst/*-journal && cp -a /src/. /dst/'`
   - Remove the old `-wal`, `-shm` and `-journal` files in host folders too: a leftover journal would roll the restored file back.
5. Start it again: `scripts/stack.sh recreate <service>`.
6. Delete the staging folder. `rm` does not erase disk blocks, so keep staging on an encrypted disk.

Never put an older audit chain (`callstate-audit`, `studio-audit`, `tools-audit`) over a live one. Restore a chain only when the live one is lost.

## What a backup does not hold

- `.secrets`, `.secrets/audit` and `.pki` (credentials, audit keys, certificates). A bare restore needs them from your own escrow.
- Voiceprint templates (the sealed store is under `.secrets/demo`).
- Langfuse ClickHouse and MinIO (traces and media).
- Console sessions: everyone signs in again after a restore.
