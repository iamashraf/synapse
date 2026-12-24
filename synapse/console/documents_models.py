"""The documents API's request and response models. Every string a response carries has a pattern or goes through the masker (masking.check_models)."""
import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, StrictBool

from . import masking
from .calls_api import Stamp
from .masking import DocMasked, safe
from .names import APPROVER

DOC_ID = re.compile(r"[a-z][a-z0-9-]{0,40}")
NAME = re.compile(r"[a-z][a-z0-9-]{0,40}\.(pdf|docx|md|txt)")
MAX_UPLOAD = 2_000_000
MAX_BODY = MAX_UPLOAD * 4 // 3 + 4096
TAGS = ("accounts", "cards", "fees", "international", "lending", "mortgages", "offers", "payments", "savings", "service")
Tag = Literal[TAGS]


class UploadIn(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    filename: str = Field(pattern=f"^(?:{NAME.pattern})$", max_length=60)
    content_b64: str = Field(min_length=4, max_length=MAX_UPLOAD * 4 // 3 + 8)
    audience: Literal["public", "verified"]
    tags: list[Tag] = Field([], max_length=len(TAGS))
    format: Literal["okf_v2"] | None = None   # sent only when chosen (the upload forwards exclude_defaults); the knowledge service checks it is on offer


class ConfirmIn(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    confirm: StrictBool
    confirm_id: str


class ApproveIn(ConfirmIn):
    supersedes: str | None = Field(None, pattern=f"^(?:{DOC_ID.pattern})$")


class ProviderSync(BaseModel):
    """One provider's state for a document: what the provider confirmed, not what we sent. The code is a fixed word of ours, never the provider's text."""
    provider: safe(r"[A-Za-z0-9_-]{1,40}")
    state: Literal["synced", "pending", "failed", "read_only"]
    code: safe(r"[a-z][a-z0-9_]{0,39}") | None = None
    index_version: safe(r"[A-Za-z0-9._:+-]{1,64}") | None = None


class Sync(BaseModel):
    """The document's trip to the grounding providers. none: nothing is sent from here (a draft, or the bank's own document)."""
    state: Literal["synced", "pending", "failed", "read_only", "none"] = "none"
    providers: list[ProviderSync] = Field([], max_length=8)


class Item(BaseModel):
    id: safe(DOC_ID.pattern)
    title: DocMasked
    audience: Literal["public", "verified"]
    effective_date: safe(r"\d{4}-\d\d-\d\d")
    chars: int = Field(ge=0, le=10**8)
    sha256: safe(r"[0-9a-f]{64}")
    status: Literal["draft", "approved", "withdrawn", "purged"]
    purged_at: Stamp = None   # set when status is purged: the file is hollow, the id stays taken
    builtin: bool
    superseded: bool = False   # a withdrawn document a newer edition replaced: the list reads Superseded, not Withdrawn
    tags: list[Tag] = Field([], max_length=len(TAGS))
    sync: Sync = Field(default_factory=Sync)


class Detail(Item):
    approved_by: safe(APPROVER.pattern)
    sections: int = Field(ge=0, le=10**6)
    preview: DocMasked
    withdrawn_by: safe(APPROVER.pattern) | None = None
    withdrawn_at: Stamp = None
    superseded_by: safe(DOC_ID.pattern) | None = None


class Uploaded(Detail):
    upload_sha256: safe(r"[0-9a-f]{64}")
    upload_bytes: int = Field(ge=0, le=MAX_UPLOAD)


class ItemList(BaseModel):
    documents: list[Item] = Field(max_length=1000)
    reconciler: dict[safe(r"[A-Za-z0-9_-]{1,40}"), Literal["ok", "incomplete", "unreachable", "starting"]] = Field({}, max_length=8)   # a provider's list that outgrew the page cap says incomplete
    sync_log: Literal["ok", "broken"] = "ok"   # set by the console, never read from the knowledge service: "broken" is a sync log with a gap or a rewritten link


class SyncEvent(BaseModel):
    """One terminal outcome of a document's trip to a provider, as the knowledge service's chained log has it: ids, hashes, versions, fixed words."""
    seq: int = Field(ge=1, le=2**62)
    ts: safe(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ")
    doc_id: safe(DOC_ID.pattern)
    provider: safe(r"[A-Za-z0-9_-]{1,40}")
    op: Literal["put", "delete", "unroute"]
    result: Literal["delivered", "withdrawn_verified", "unrouted", "failed"]
    code: safe(r"[a-z][a-z0-9_]{0,39}|")
    sha: safe(r"[0-9a-f]{0,16}")
    index_version: safe(r"[A-Za-z0-9._:+-]{0,64}")
    withdrawn_index_version: safe(r"[A-Za-z0-9._:+-]{0,64}")
    hash: safe(r"[0-9a-f]{64}")


class SyncLog(BaseModel):
    events: list[SyncEvent] = Field(max_length=200)
    prev_seq: int = Field(ge=0, le=2**62)   # the event just before the first one: where the console checks the link
    prev_hash: safe(r"[0-9a-f]{64}")


class FlagState(BaseModel):
    """A supports flag an entry requires, against its provider's last fetched capabilities: unknown when that fetch failed."""
    flag: safe(r"[a-z][a-z0-9_]{0,39}")
    state: Literal["met", "unmet", "unknown"]


class ProviderView(BaseModel):
    """One grounding entry as the knowledge service reports it: no URL, token, peer or raw capabilities."""
    name: safe(r"[A-Za-z0-9_-]{1,40}")
    ground_path: safe(r"(/[A-Za-z0-9_~.-]{1,64}){1,8}")
    store: safe(r"[A-Za-z0-9_-]{1,40}")
    requires: list[FlagState] = Field([], max_length=16)
    health: Literal["ok", "unusable", "unreachable"]
    breaker: Literal["closed", "open", "half_open"]


class ProvidersView(BaseModel):
    providers: list[ProviderView] = Field(max_length=16)
    ingest_formats: list[Literal["okf_v2"]] = Field([], max_length=1)


masking.check_models([ItemList, Detail, Uploaded, SyncLog, ProvidersView])
