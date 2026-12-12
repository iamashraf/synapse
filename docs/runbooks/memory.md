# Memory runbook: retention sweep and erasure

The memory service keeps episodes and facts about verified customers. This page is for the operator: how to check the 90-day sweep, how to run and prove an erasure, and what to do when either fails.

## Where the data is

| Path (memory volume, `results/stack/memory`) | Holds |
|---|---|
| `memory.db` | Transcripts (FTS5 `mem`), `checkpoints`, `episodes`, `fact_map` (no fact text), `jobs`, `erased` (tombstone), `forgotten` (1 h fence) |
| `mem0/history.db` | Mem0's history; emptied after every write |
| `mem0/qdrant/collection/facts/storage.sqlite` | Fact text and vectors |
| `mem0/config.json` | Mem0's own install id; no customer data |
| `audit/` | The signed audit chain (key folder `.secrets/audit/memory`): erasure, fact and retention rows with call ids, customer ids and counts, never text. Verify with `scripts/audit_verify.py` |
| `audit.jsonl` | Rows from before the chain, and any row the typed chain cannot hold. Read-only history; backup restore still reads it |

Back up and restore `memory.db` and `mem0/` together. A restore of one without the other is repaired at the next start: points no map row names are deleted, map rows whose point is gone are dropped, one `memory.orphan` audit row.

## Retention sweep

The sweep runs at start and every 24 hours. It deletes facts 90 days past their last write. Separately, each customer holds at most 50 facts: a new fact over the cap evicts the weakest tier first, then the oldest within that tier. Claim and recall stop serving a fact the moment it expires, so the sweep only removes the bytes.

- Check it ran: `grep memory.retention results/stack/memory/audit/audit-*.jsonl | tail -1` shows a row with `"action":"memory.retention"` and `"count":N`. No row means nothing expired that day.
- `memory vacuum not done (SQLITE_FULL)` in the log: the facts are deleted and their pages zeroed, but VACUUM could not finish. Free disk (and `/tmp`, a tmpfs in the container), then restart `memory`: the startup sweep retries at the next expiry. To force it now: stop `memory`, `sqlite3 <file> VACUUM` on both Mem0 files above, start it.
- Fact count: `GET /healthz` answers `{"status": "ok", "facts": N}`. Alert over 15,000: Qdrant local holds every point in memory and warns over 20,000.

## Erasure

Two routes erase every layer of one customer: the caller's own forget (`DELETE /calls/{id}/memory`, strong tier) and staff (`DELETE /customers/{id}/memory`, staff token, called by call-state's forget). Both delete transcripts, checkpoints, episodes, every Mem0 point of the customer, Mem0's history, the map rows and queued jobs, then write the tombstone.

Prove an erasure on a running stack (a test customer, never a real one):

1. Make a call as the test customer and say a word that appears nowhere else, with no digits (for example `zanzibarquokka`).
2. Wait for the extractor (one minute after hang-up), then `grep -rl zanzibarquokka results/stack/memory/` must list `memory.db` and Qdrant's `storage.sqlite`.
3. Erase the customer from the console's Privacy page.
4. `grep -rl zanzibarquokka results/stack/memory/` must print nothing.

| Symptom | Meaning | Action |
|---|---|---|
| Erase answers 500 | Mem0 failed mid-way. The tombstone and job deletion committed first, so nothing new lands | Run the erase again; every step is idempotent |
| Canary still found after a 200 | A secure-delete setting is off | Stop `memory`; `sqlite3 <file> VACUUM` on each file the grep lists; report it: `tests/test_memory_erasure.py` should have caught it |
| A job for an erased customer | 409 `job gone`: the tombstone refused it | None |

The tombstone (`erased`) keeps the customer id for good. Never delete it: it stops a job from a restored backup writing the customer back.
