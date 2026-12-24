"""A fake provider with the contract rev 8 purge route (docs/tech/ground-contract-rev8-purge-proposal.md), on top of the v0.3 write fake. Test-only.

The reply shapes are the real providers' (open.md), not the host's wishes: a stamp that ends in +00:00 or has a fraction, a dry run with no `caches`, a withdrawn
tombstone with no record hash, a new request id that is a 409 or returns the first receipt, a DELETE of a purged id that is a 200."""
import json
from urllib.parse import urlparse

from ingest_fakes import READ, WRITE, IngestFake, Reply, err

PURGE = "purge-token-cccc"
STORES = ("index", "text", "vectors", "derived", "cache", "backups")
PURGE_CAPS = {"supports": {"ingest": True, "ingest_async": False, "purge": True},
              "limits": {"max_query_chars": 300, "max_document_bytes": 2000, "max_documents": 50, "document_id_pattern": "^[a-z0-9][a-z0-9-]{0,99}$",
                         "reserved_ids": ["index", "log"], "purge_complete_days": 35, "backup_retention_days": 35}}
STAMPS = {"z": "2026-12-23T10:00:00Z", "offset": "2026-12-23T10:00:00+00:00", "fraction": "2026-12-23T10:00:00.123456+00:00",
          "foreign": "2026-12-23T11:00:00+01:00"}


class PurgeFake(IngestFake):
    """.purged: id -> the receipt it holds; .slow: the next purges leave the vectors hidden (202) until advance(); .backups: the backups stay hidden (202) until advance(),
    as at citetrail and citesearch; .purge_bodies: every purge body seen. The flavours: .stamp (STAMPS), .omit_caches, .hashless (a withdrawn record shows no hash and any
    hash is taken; "all": a retained edition shows none either), .again (a new request id for a purged id: "conflict" 409 purge_conflict, "purged" 409 purged, "first" the first receipt)."""

    def __init__(self, caps=None, slow=False, backups=False, stamp="z", omit_caches=False, hashless=False, again="conflict", **kw):
        super().__init__(caps={**PURGE_CAPS, **(caps or {})}, **kw)
        self.purged: dict[str, dict] = {}
        self.slow, self.backups, self.stamp, self.omit_caches, self.hashless, self.again = slow, backups, STAMPS[stamp], omit_caches, hashless, again
        self.purge_bodies, self.max_tombstones = [], 1000

    def state(self, id, rec, withdrawn=False) -> dict:
        out = super().state(id, rec, withdrawn)
        if self.hashless and (withdrawn or self.hashless == "all"):
            out.pop("record_sha256")
        return out

    def receipt(self, id) -> dict:
        r = self.purged[id]
        return {"purge_id": r["purge_id"], "id": id, "purged_at": self.stamp, "index_version": f"v{self.version}", "backups_expire_on": "2027-01-27",
                "stores": r["stores"], **({"purge_request_id": r["request"]} if r.get("with_request") else {})}

    def advance(self):
        for r in self.purged.values():
            r["stores"] = dict.fromkeys(STORES, "erased")

    def restore_live(self, id, rec):
        """A restore from backup: the purged id is live again."""
        self.purged.pop(id, None)
        self.tombstones.pop(id, None)
        self.docs[id] = rec

    def handle(self, method, path, headers, raw) -> Reply:
        url, auth = urlparse(path), headers.get("Authorization", "")
        parts = url.path.split("/")
        if len(parts) >= 4 and parts[:3] == ["", "v1", "documents"]:
            id = parts[3]
            if len(parts) == 5 and parts[4] == "purge" and method == "POST":
                return self.purge(id, auth, raw)
            if method == "GET" and len(parts) == 4 and auth in (f"Bearer {PURGE}", f"Bearer {WRITE}") and id in self.purged:
                return Reply(410, {"error": "purged", **{k: v for k, v in self.receipt(id).items() if k != "purge_request_id"}})
            if method == "GET" and len(parts) == 4 and auth == f"Bearer {PURGE}":
                return super().handle(method, path, {**headers, "Authorization": f"Bearer {WRITE}"}, raw)
            if method == "PUT" and id in self.purged:
                return err(409, "purged")
            if method == "DELETE" and id in self.purged and auth == f"Bearer {WRITE}":
                return Reply(200, {**self.state(id, self.tombstones[id], True), "purged": True})   # a no-op 200, not a 410
        return super().handle(method, path, headers, raw)

    def purge(self, id, auth, raw) -> Reply:
        if auth == f"Bearer {WRITE}" or auth == f"Bearer {READ}":
            return err(403, "forbidden")
        if auth != f"Bearer {PURGE}":
            return err(401, "unauthorized")
        body = json.loads(raw)
        self.purge_bodies.append(body)
        if id in self.purged:
            r = self.purged[id]
            if self.again != "first" and body["purge_request_id"] != r["request"]:
                return err(409, "purged" if self.again == "purged" else "purge_conflict")
            if self.again == "conflict" and body["expected_record_sha256"] != r["sha"]:
                return err(409, "purge_conflict")
            return Reply(200 if r["stores"]["backups"] == "erased" else 202, {**self.receipt(id), "purge_request_id": r["request"]})
        live = self.docs.get(id)
        if id in self.docs and not (live or {}).get("superseded_by"):
            return err(409, "current_edition")
        if live:   # a retained edition (superseded, kept as history): purgeable, and checked against its hash
            self.tombstones[id] = self.docs.pop(id) | {"withdrawn_index_version": self.bump()}
        if id not in self.tombstones:
            if len(self.tombstones) >= self.max_tombstones:
                return err(413, "too_large", "documents")
            self.tombstones[id] = {"revision": 0, "content_sha256": "0" * 64, "record_sha256": "0" * 64, "labels": [], "withdrawn_index_version": self.bump()}   # an unseen id: a text-free tombstone
        tomb = self.tombstones[id]
        if not self.hashless and body["expected_record_sha256"] != tomb["record_sha256"]:
            return err(409, "sha_mismatch")
        if body["dry_run"]:
            dry = {"purge_request_id": body["purge_request_id"], "id": id, "state": "withdrawn", "artifacts": [{"store": "index", "count": 4}, {"store": "text", "count": 1}],
                   "editions": [id], "caches": [{"store": "query_cache", "count": 2}], "backup_retention_days": 35}
            return Reply(200, {k: v for k, v in dry.items() if not (self.omit_caches and k == "caches")})
        self.bump()   # the tombstone stays: a list shows the purged id as withdrawn and a DELETE of it is a no-op, as the proposal says
        hidden = {s for s in STORES if (self.slow and s == "vectors") or (self.backups and s == "backups")}
        stores = {s: "hidden" if s in hidden else "erased" for s in STORES}
        self.purged[id] = {"purge_id": f"pg-{len(self.purged) + 1:04d}", "request": body["purge_request_id"], "sha": body["expected_record_sha256"], "stores": stores}
        return Reply(202 if hidden else 200, {**self.receipt(id), "purge_request_id": body["purge_request_id"]})
