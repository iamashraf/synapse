# Prompt cache tools: do it by hand

These steps count each call site's prompt prefix and replay a simulated cache. No model reply is generated. Run from a checkout with `.venv`.

## Before you start

- `ant auth status` shows an active credential.

## Steps

1. Run `PYTHONPATH=. .venv/bin/python scripts/cache_count_tokens.py`. Expect one row per call site (voice agents, observers, the studio assistant, the eval judge tools): site, model, token count, `over` or `UNDER`, and a note.
2. Read the rows. `over` means the prefix passes the 512 token floor and can be cached. `UNDER` means it cannot.
3. Run `PYTHONPATH=. .venv/bin/python scripts/cache_replay.py --simulate`. Expect a first line `source: SIMULATED (call gap 180s, ...)`, a row per site, and an `ALL` row.
4. Read the `hit ratio` column: cache reads over input plus cache creation plus cache reads.

## Reset

Nothing changed.
