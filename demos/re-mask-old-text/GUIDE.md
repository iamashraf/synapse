# Re-mask old stored text: do it by hand

These steps repeat the demo without the spec. Everything runs in a terminal in the repo checkout (it needs `.venv`).

## Steps

1. Make the scratch stores: `.venv/bin/python e2e/demo/pl_scratch.py stores /tmp/pl/s`, then `cd /tmp/pl/s`.
2. `sqlite3 memory.db "select text from checkpoints"`. Expect `my pin is 482`.
3. Dry run: `.venv/bin/python scripts/remask_stored.py --state-db state.db --memory-db memory.db | grep rows_changed`. Expect 4.
4. Apply: `CALLSTATE_PORT=18800 MEMORY_PORT=18801 .venv/bin/python scripts/remask_stored.py --state-db state.db --memory-db memory.db --apply --backup-dir backup | grep rows_changed`. Expect 4. (Run from the repo with absolute paths; the ports skip the live-service check.)
5. Read the text again. Expect `my pin is [number withheld]`.
6. Apply again with `--backup-dir backup2`. Expect `rows_changed: 0`.

## Reset

Only `$DEMO_OUT/re-mask-old-text/scratch/` (two scratch databases and two backup folders; the backups hold the made-up clear text).
