"""The purge wire (contract rev 8 proposal, docs/tech/ground-contract-rev8-purge-proposal.md): the request, the dry run reply and the receipt, read strictly.
Pure: no I/O, no logging. A reply never carries text, and an error here is a fixed word."""
import re
from dataclasses import dataclass
from datetime import datetime

from synapse.knowledge.ground.ingest_wire import HEX64, WireError

REASONS = ("retention", "erasure", "legal", "mistake")
REQUEST_ID = re.compile(r"[A-Za-z0-9_-]{8,64}")
STORE = re.compile(r"[a-z][a-z_]{0,19}")
STORE_STATES = frozenset({"hidden", "erased"})
MAX_STORES = 12
DAY = re.compile(r"\d{4}-\d\d-\d\d")
STAMP = re.compile(r"(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(?:\.(\d{1,9}))?(?:Z|\+00:00)")   # RFC 3339 UTC (upper case): a provider writes Z or +00:00, with or without a fraction


def request_body(*, purge_request_id: str, expected_record_sha256: str, reason: str, dry_run: bool, audit_id: str, approved_by: str) -> dict:
    """The POST body. Every field is checked here, so a bad value never reaches the wire."""
    if not REQUEST_ID.fullmatch(purge_request_id) or not HEX64.fullmatch(expected_record_sha256) or reason not in REASONS or not audit_id or not approved_by:
        raise WireError("invalid")
    return {"purge_request_id": purge_request_id, "expected_record_sha256": expected_record_sha256, "reason": reason, "dry_run": dry_run,
            "audit_id": audit_id, "approved_by": approved_by}


@dataclass(frozen=True)
class DryRun:
    """What a purge would remove at one provider: counts per store, kept generations and caches. Nothing was changed."""
    id: str
    state: str
    artifacts: tuple[tuple[str, int], ...]
    editions: tuple[str, ...]
    caches: tuple[tuple[str, int], ...]
    backup_retention_days: int | None = None


@dataclass(frozen=True)
class Receipt:
    """A purge as the provider reports it. `purge_request_id` is absent from the 410 a GET answers with."""
    id: str
    purge_id: str
    purged_at: str
    index_version: str
    stores: tuple[tuple[str, str], ...]
    purge_request_id: str | None = None
    backups_expire_on: str | None = None

    @property
    def verified(self) -> bool:
        """Serving has stopped everywhere: every store is at least hidden."""
        return bool(self.stores) and all(s in STORE_STATES for _, s in self.stores)

    @property
    def complete(self) -> bool:
        """Every store is erased."""
        return self.verified and all(s == "erased" for _, s in self.stores)


def utc_stamp(v) -> str:
    """A UTC stamp in either RFC 3339 form, kept as one form: the same time to the microsecond, ending in Z. A leap second and hour 24 are refused (strptime does)."""
    m = isinstance(v, str) and STAMP.fullmatch(v.upper())
    if not m:
        raise WireError("schema")
    try:
        t = datetime.strptime(m[1], "%Y-%m-%dT%H:%M:%S")
    except ValueError:
        raise WireError("schema") from None
    return f"{t.isoformat()}{'.' + m[2][:6].ljust(6, '0') if m[2] else ''}Z"


def _id(v, limit: int = 200) -> bool:
    return isinstance(v, str) and 0 < len(v) <= limit


def _counts(rows) -> tuple[tuple[str, int], ...]:
    if not isinstance(rows, list) or len(rows) > MAX_STORES:
        raise WireError("schema")
    out = []
    for r in rows:
        if not isinstance(r, dict) or not isinstance(r.get("store"), str) or not STORE.fullmatch(r["store"]) or type(r.get("count")) is not int or r["count"] < 0:
            raise WireError("schema")
        out.append((r["store"], r["count"]))
    return tuple(out)


def dry_run_of(obj) -> DryRun:
    if not isinstance(obj, dict) or not _id(obj.get("id")) or not _id(obj.get("state"), 40) or not isinstance(obj.get("editions"), list) or len(obj["editions"]) > 64:
        raise WireError("schema")
    days = obj.get("backup_retention_days")
    if not all(_id(e) for e in obj["editions"]) or not (days is None or (type(days) is int and days >= 0)):
        raise WireError("schema")
    return DryRun(obj["id"], obj["state"], _counts(obj.get("artifacts", [])), tuple(obj["editions"]), _counts(obj.get("caches", [])), days)   # a provider may leave either list out; a null is still refused


def receipt_of(obj) -> Receipt:
    if not isinstance(obj, dict) or not all(_id(obj.get(k)) for k in ("id", "purge_id", "index_version")):
        raise WireError("schema")
    at, stores, rid, exp = obj.get("purged_at"), obj.get("stores"), obj.get("purge_request_id"), obj.get("backups_expire_on")
    if not isinstance(stores, dict) or len(stores) > MAX_STORES:
        raise WireError("schema")
    if not all(STORE.fullmatch(n) and isinstance(s, str) and (s in STORE_STATES) for n, s in stores.items()):
        raise WireError("schema")
    if not (rid is None or (isinstance(rid, str) and REQUEST_ID.fullmatch(rid))) or not (exp is None or (isinstance(exp, str) and DAY.fullmatch(exp))):
        raise WireError("schema")
    return Receipt(obj["id"], obj["purge_id"], utc_stamp(at), obj["index_version"], tuple(sorted(stores.items())), rid, exp)

