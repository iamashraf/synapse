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
    status: Literal["draft", "approved", "withdrawn"]
    builtin: bool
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


masking.check_models([ItemList, Detail, Uploaded])
