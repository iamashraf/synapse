"""The write path's wire shapes (contract v0.3 ingest, a draft): the document the host sends, the two hashes the contract fixes, and the
provider's DocumentState read strictly. Pure: no I/O, no logging. Nothing here holds a token, and an error never carries text."""
import hashlib
import json
import re
from dataclasses import dataclass

STATES = frozenset({"pending", "indexed", "failed", "withdrawn", "unrouted"})
HEX64 = re.compile(r"[0-9a-f]{64}")
MAX_SUPERSEDES = 16   # DocumentPut.supersedes maxItems in contract v0.3; a provider may declare a lower limits.max_supersedes
DATE = re.compile(r"\d{4}-\d\d-\d\d")
CODE = re.compile(r"[a-z][a-z0-9_]{0,39}")   # a provider's error code is shown only when it has this shape


class WireError(ValueError):
    """The bytes or the file break a rule of the wire. Fixed text: never the content."""


def body_of(file_text: str) -> str:
    """The body only (M4): what follows the front matter, by the split docstore uses. The whole file is never hashed or sent."""
    parts = file_text.split("---\n", 2)
    if len(parts) < 3 or parts[0] != "":
        raise WireError("no front matter")
    return parts[2]


def text_sha256(text: str) -> str:
    """The contract's content_sha256: the exact PUT text as raw UTF-8 bytes. The one place it is computed (the console listing uses it too)."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _canonical(obj: dict) -> bytes:
    """RFC 8785 for these types (strings, arrays of strings): sorted keys, no spaces, UTF-8, no ASCII escapes."""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


@dataclass(frozen=True)
class Doc:
    """One document as the provider is to hold it. The sets are sorted and de-duplicated, an empty optional is left out (I2)."""
    id: str
    text: str
    labels: tuple[str, ...]
    effective_date: str
    tags: tuple[str, ...] = ()
    approved_by: str = ""
    source: str = ""
    supersedes: tuple[str, ...] = ()
    keep_superseded: bool = False   # contract v0.4: retain the superseded editions instead of tombstoning them; hashed only when true (I2)

    @property
    def content_sha256(self) -> str:
        return text_sha256(self.text)

    def _hashed(self) -> dict:
        out = {"id": self.id, "text": self.text, "labels": sorted(set(self.labels)), "effective_date": self.effective_date,
               "tags": sorted(set(self.tags)), "approved_by": self.approved_by, "source": self.source, "supersedes": sorted(set(self.supersedes))}
        out = {k: v for k, v in out.items() if v not in ("", [], None)}
        return out | ({"keep_superseded": True} if self.keep_superseded and self.supersedes else {})

    @property
    def record_sha256(self) -> str:
        return hashlib.sha256(_canonical(self._hashed())).hexdigest()

    def put_json(self, revision: int | None = None) -> dict:
        """The PUT body: the hashed fields except id (it is in the path), content_sha256, and a revision only when one is wanted."""
        body = {k: v for k, v in self._hashed().items() if k != "id"} | {"content_sha256": self.content_sha256}
        return body | ({"revision": revision} if revision else {})


@dataclass(frozen=True)
class RemoteDoc:
    """A DocumentState: what the provider holds for an id, never its text."""
    id: str
    revision: int
    state: str
    index_version: str
    content_sha256: str | None = None
    record_sha256: str | None = None
    withdrawn_index_version: str | None = None
    poll_after_ms: int = 0
    error_code: str | None = None
    superseded_by: str | None = None   # v0.4: the immediate successor of a retained edition
    valid_until: str | None = None   # v0.4: the exclusive UTC end date of a retained edition


def _str(v) -> bool:
    return isinstance(v, str) and bool(v) and len(v) <= 200


def _opt_hex(v) -> str | None:
    if v is None:
        return None
    if not (isinstance(v, str) and HEX64.fullmatch(v)):
        raise WireError("schema")
    return v


def state_of(obj) -> RemoteDoc:
    """One DocumentState from decoded JSON. Anything else is a WireError."""
    if not isinstance(obj, dict) or not _str(obj.get("id")) or not _str(obj.get("index_version")) or obj.get("state") not in STATES:
        raise WireError("schema")
    rev, poll, err, wiv = obj.get("revision"), obj.get("poll_after_ms", 0), obj.get("error"), obj.get("withdrawn_index_version")
    by, until = obj.get("superseded_by"), obj.get("valid_until")
    if type(rev) is not int or rev < 0 or type(poll) is not int or poll < 0 or (wiv is not None and not _str(wiv)) \
            or (by is not None and not _str(by)) or (until is not None and not (_str(until) and DATE.fullmatch(until))):
        raise WireError("schema")
    code = err.get("code") if isinstance(err, dict) else None
    return RemoteDoc(obj["id"], rev, obj["state"], obj["index_version"], _opt_hex(obj.get("content_sha256")), _opt_hex(obj.get("record_sha256")),
                     wiv, poll, code if isinstance(code, str) and CODE.fullmatch(code) else None, by, until)

