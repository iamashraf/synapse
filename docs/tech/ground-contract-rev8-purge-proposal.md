# Contract rev 8 proposal: purge (host: Synapse)

Status: proposal on top of v0.4 rev 7. Additive only. A provider that does not declare `supports.purge` is unchanged.

Withdraw stops serving. Purge destroys. They are two operations with two tokens. A purged id is a tombstone for good: the same text may come back later under a new id and goes through normal ingest.

## Capabilities

| Field | Type | Meaning |
|---|---|---|
| `supports.purge` | boolean | absent means false. The host never sends a purge to a provider without it |
| `limits.purge_complete_days` | integer | the most days from a purge until every store is `erased` |
| `limits.backup_retention_days` | integer | days a backup that holds the text lives. 0 means no backups |

## POST /v1/documents/{id}/purge

Auth: the purge token only, in the same bearer header. The write token is refused (403 `forbidden`). The purge token is refused on every route except this one and `GET /v1/documents/{id}` (to verify). A leaked write token can withdraw, never destroy.

Request:

```json
{"purge_request_id": "pr-7f3a9c", "expected_record_sha256": "<64 hex>", "reason": "retention",
 "dry_run": true, "audit_id": "aud-2291", "approved_by": "jsmith"}
```

- `purge_request_id`: 8 to 64 characters from `[A-Za-z0-9_-]`. The idempotency key.
- `expected_record_sha256`: the record hash the host last saw for the id. A different hash is 409 `sha_mismatch`.
- `reason`: `retention`, `erasure`, `legal` or `mistake`. For `erasure` the provider keeps no text hash in its purge record.
- `audit_id`: the host's audit row. `approved_by`: one owner approval, inside the request. The provider stores both, never text.
- Only a withdrawn or superseded document may be purged. A current edition is 409 `current_edition`: withdraw it first.

### Dry run reply (200, nothing changes)

```json
{"purge_request_id": "pr-7f3a9c", "id": "runbook-v1", "state": "withdrawn",
 "artifacts": [{"store": "index", "count": 14}, {"store": "text", "count": 1}, {"store": "vectors", "count": 14}, {"store": "derived", "count": 3}],
 "editions": ["runbook-v1"],
 "caches": [{"store": "query_cache", "count": 5}],
 "backup_retention_days": 35}
```

`editions` lists every kept generation of the id that the purge removes.

### Real reply (200 done, 202 stores still moving)

```json
{"purge_id": "pg-0042", "id": "runbook-v1", "purge_request_id": "pr-7f3a9c", "purged_at": "2026-12-23T10:00:00Z",
 "index_version": "iv-88", "backups_expire_on": "2027-01-27",
 "stores": {"index": "erased", "text": "erased", "vectors": "hidden", "derived": "erased", "cache": "erased", "backups": "hidden"}}
```

- Each store is `hidden` (never served, bytes still on disk) or `erased` (bytes gone). Either reply is sent only after every store is at least `hidden`: 200 means every store is `erased`, or only backups are left before `backups_expire_on`. 202 means serving has stopped and some store is still moving.
- `index_version` changes once, when the purge takes effect.
- Retry with the same `purge_request_id` and body returns the same receipt with current store statuses. The same id with another body is 409 `purge_conflict`.
- A provider without `supports.purge` answers 422 `unsupported`. An unknown id is 404.

## After a purge

- GET `/v1/documents/{id}` is 410 with `{"error": "purged", "id", "purge_id", "purged_at", "index_version", "stores"}`. The host reads `stores` here to verify.
- PUT of a purged id is 409 `purged`. It is never stored as a new or a retained edition.
- A purged id never appears in a ground reply (extends E12). A list shows it as `withdrawn`.
- A purged id may stay in another record's `supersedes` (E7: it is only an id). Dates and links of a purged middle edition stay.

## E17 (one added line)

E17: a PUT for an id that has a purge record is 409 `purged`, whatever its content.

## Host rules (for the provider's information)

- The host sends a purge only after the withdraw is confirmed at that provider, and retries with the same `purge_request_id` until GET shows every store at least `hidden` (host state `verified`).
- Host state `complete` means every store is `erased`, or only backups are left before `backups_expire_on`. The host alarms when a purge is not complete after `purge_complete_days`.
- The host alerts when a purged id answers 200 on GET (a restore from backup) and sends a new purge. The provider replays its purge ledger after any restore before it serves.
- The host's own copies (file, caches, quoted text in answer logs for `erasure`) are the host's to erase.

## Open questions for providers

1. Is `hidden` then `erased` honest for your vector index (compaction time)?
2. Can you take a second token with its own route scope?
3. An unknown id is 404 here. Do you want a purge tombstone for it instead, so a late PUT can never land?
