# Contract rev 8: purge (host: Synapse)

Status: accepted rev 8 (owner, 2026-12-23), on top of v0.4 rev 7. All three providers (citetrail, citemind, citesearch) have answered. Additive only. A provider that does not declare `supports.purge` is unchanged.

Withdraw stops serving. Purge destroys. They are two operations with two tokens. A purged id is a tombstone for good: the same text may come back later under a new id and goes through normal ingest.

## Capabilities

| Field | Type | Meaning |
|---|---|---|
| `supports.purge` | boolean | absent means false. The host never sends a purge to a provider without it |
| `limits.purge_complete_days` | integer | the most days from a purge until EVERY store reads `erased` |
| `limits.backup_retention_days` | integer | an operator config value, default 0 unless set: days a backup that holds the text lives |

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
- `audit_id`: the id the host's records share with the provider. The console sends its `purge_request_id` here, so one id joins the provider record, the knowledge ledger and the console audit row. `approved_by`: one owner approval, inside the request. The provider stores both, never text.
- The purge token is a third secret per provider (host file `knowledge_<provider>_purge_token`). The client certificate is the existing ingest identity: no new PKI.
- Only a withdrawn or superseded document may be purged. A current edition is 409 `current_edition`: withdraw it first.

### Dry run reply (200, nothing changes)

```json
{"purge_request_id": "pr-7f3a9c", "id": "runbook-v1", "state": "withdrawn",
 "artifacts": [{"store": "index", "count": 14}, {"store": "text", "count": 1}, {"store": "vectors", "count": 14}, {"store": "derived", "count": 3}],
 "editions": ["runbook-v1"],
 "caches": [{"store": "query_cache", "count": 5}],
 "backup_retention_days": 35}
```

`editions` lists every kept generation of the id that the purge removes, including old bundle versions kept next to the live bundle. `artifacts` and `caches` cover index, text, vectors (sub-span vectors too), derived data, the answer cache and the query-embedding cache. The purge removes only the id's own bytes: dates and links of a purged middle edition stay.

### Real reply (200 done, 202 stores still moving)

```json
{"purge_id": "pg-0042", "id": "runbook-v1", "purge_request_id": "pr-7f3a9c", "purged_at": "2026-12-23T10:00:00Z",
 "index_version": "iv-88", "backups_expire_on": "2027-01-27",
 "stores": {"index": "erased", "text": "erased", "vectors": "hidden", "derived": "erased", "cache": "erased", "backups": "hidden"}}
```

- Each store is `hidden` (never served, bytes still on disk) or `erased` (bytes gone). Either reply is sent only after every store is at least `hidden`. Vectors may read `hidden` until compaction. 200 means every store is `erased`. 202 means serving has stopped and some store is still moving.
- `index_version` changes once, when the purge takes effect.
- Retry with the same `purge_request_id` and body returns the same receipt with current store statuses. The same id with another body is 409 `purge_conflict`.
- A provider without `supports.purge` answers 422 `unsupported`.
- An unknown id creates a text-free purge tombstone and answers like a real purge (the host sends `expected_record_sha256` as 64 zeros), so a late PUT can never land. Tombstones are bounded by the provider's `MAX_TOMBSTONES`. At the bound the provider answers 413 `too_large` with field `documents` (the existing code, no new one). The host marks the row failed and alerts, never silently.

## After a purge

- GET `/v1/documents/{id}` is 410 with `{"error": "purged", "id", "purge_id", "purged_at", "index_version", "stores"}`. The host reads `stores` here to verify.
- PUT of a purged id is 409 `purged`. It is never stored as a new or a retained edition.
- A purged id never appears in a ground reply (extends E12). A list shows it as state `withdrawn` with `purged: true`. DELETE of a purged id is a no-op 200.
- A purged id may stay in another record's `supersedes` (E7: it is only an id). Dates and links of a purged middle edition stay.

## E17 (one added line)

E17: a PUT for an id that has a purge record is 409 `purged`, whatever its content.

## Host rules (for the provider's information)

- The host sends a purge only after the withdraw is confirmed at that provider, and retries with the same `purge_request_id` until GET shows every store at least `hidden` (host state `verified`).
- Host state `complete` means every store is `erased`. The host alarms when a purge is not complete after `purge_complete_days`.
- The host alerts when a purged id answers 200 on GET (a restore from backup) and sends a new purge. The provider keeps its purge ledger in its state plus a replayed ledger file, and replays it after any restore before it serves, so a restore cannot lose a purge. A test must prove that orphaned vector files are pruned.
- The host's own copies (file, caches, quoted text in answer logs for `erasure`) are the host's to erase.

## Provider readings

What each provider answered. The host copes with all of them.

| Point | citetrail | citemind | citesearch |
|---|---|---|---|
| 200 or 202 | 202 while `backups` is `hidden`, until `backups_expire_on` | 200 (no backups) | 202 while `backup_retention_days` is above 0 |
| `purge_complete_days` | equals `backup_retention_days` | 0 | equals `backup_retention_days` |
| Withdrawn id with no stored hash | hash checked only when held | any 64 hex, logged `sha_unchecked` | not checked, logged `sha_unchecked` |
| New `purge_request_id` for a purged id | 409 `purged` | first receipt returned | 409 `purged` |
| DELETE of a purged id | no-op 200 | no-op 200 | no-op 200 |
| Unknown id | tombstone, hash 64 zeros | tombstone, hash 64 zeros | tombstone, hash 64 zeros |

The host refuses a second purge of one document before any provider call, so the two answers to a new request id never reach a person. Open points still with the owner: the legal deadline for an erasure and legal-hold rules.
