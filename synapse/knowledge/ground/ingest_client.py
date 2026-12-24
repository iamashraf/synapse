"""Synchronous client for a provider's write path: PUT, DELETE and GET on /v1/documents and the list (contract v0.3 ingest, a draft).

The same pinned peer as the read client (the stack CA plus the one peer name), but its own client certificate (tls_dir, the knowledge-ingest identity: a provider
allows writes from one identity and reads from another) and its own write token, one wall-clock
budget per call. Synchronous because the document store and its lock are: a worker thread calls it, never the event loop.
An error carries a fixed code and the status, never a response body, a document, a title or a token."""
import json
import logging
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from pathlib import Path

import httpx

from synapse.knowledge.ground.client import DEFAULT_PEER, MAX_BODY, _is_tls
from synapse.knowledge.ground.ingest_wire import (
    CODE,
    Doc,
    RemoteDoc,
    WireError,
    state_of,
)
from synapse.tls.clients import _check, sni_hook_sync, sync_transport
from synapse.tracing import inject_headers

log = logging.getLogger("synapse.knowledge.ground")
RETRY_AFTER_CAP_S = 300.0   # a write is not on a caller's clock: a provider's Retry-After is honoured far longer than a search's 30 s
ERROR_BODY = 1 << 14   # the part of an error reply that is read, to find its code
KNOWN = frozenset({"invalid", "unsupported_field", "unauthorized", "forbidden", "too_large", "overloaded", "busy", "unavailable", "stale_revision",
                   "revision_conflict", "withdrawn", "superseded", "sha_mismatch", "label_not_allowed", "purged", "current_edition", "purge_conflict", "unsupported"})   # the contract's list: any other code is only its status
PER_DOCUMENT = frozenset({400, 409, 410, 413, 422})   # 410: the id was purged
FIELD = frozenset({"id", "text", "labels", "effective_date", "supersedes", "keep_superseded", "tags", "documents", "reason", "updated_since", "content_sha256"})
BODY_CODES = frozenset({"json", "schema", "oversize"})   # a reply that broke the wire is a provider fault: try again later


class IngestError(Exception):
    """Every outcome of a write call that is not a success. `kind` says who has to act: a person for the credentials, the document's own
    outcome (stored on its row, never a breaker failure), a later retry, or the provider's configuration."""

    def __init__(self, code: str, status: int = 0, retry_after_s: float = 0.0, field: str | None = None):
        super().__init__(code)
        self.code, self.status, self.retry_after_s, self.field = code, status, retry_after_s, field
        if status == 401 or (status == 403 and code != "label_not_allowed"):
            self.kind = "credential"   # a fault for every document: the provider's ingest is marked down once
        elif status in PER_DOCUMENT or code == "label_not_allowed":
            self.kind = "document"
        elif status == 0 and code == "invalid":
            self.kind = "config"   # our own request failed its checks before it was sent: sending it again changes nothing
        elif status in (408, 429) or status >= 500 or status == 0 or code in BODY_CODES:
            self.kind = "transient"
        else:
            self.kind = "config"   # another 4xx: our request is refused as a whole


@dataclass(frozen=True)
class PutResult:
    status: int   # 200 applied, no-op or valid dry run; 202 accepted by an async provider
    doc: RemoteDoc | None   # None for a dry run that passed
    retry_after_s: float = 0.0   # a 202's Retry-After: when to look again


def _retry_after(r: httpx.Response) -> float:
    """Seconds, or an HTTP date (RFC 9110 10.2.3), capped. Anything else, or a date in the past, is no wait."""
    value = r.headers.get("Retry-After", "").strip()
    if value.isascii() and value.isdigit():
        return min(float(value), RETRY_AFTER_CAP_S)
    try:
        when = parsedate_to_datetime(value)
    except (TypeError, ValueError, IndexError):
        return 0.0
    if when.tzinfo is None:
        return 0.0
    return max(0.0, min((when - datetime.now(UTC)).total_seconds(), RETRY_AFTER_CAP_S))


def _refusal(status: int, raw: bytes, retry_after_s: float) -> IngestError:
    """The error for a non-2xx reply: the provider's code only when it is one the contract lists."""
    try:
        body = json.loads(raw)
    except (ValueError, RecursionError):
        body = None
    code = body.get("error") if isinstance(body, dict) else None
    field = body.get("field") if isinstance(body, dict) else None
    code = code if isinstance(code, str) and CODE.fullmatch(code) and code in KNOWN else f"http_{status}"
    return IngestError(code, status, retry_after_s if status in (429, 503) else 0.0, field if field in FIELD else None)


class IngestClient:
    def __init__(self, url: str, token: str, *, timeout_s: float = 5.0, server_name: str | None = None, peer: str = DEFAULT_PEER,
                 transport: httpx.BaseTransport | None = None, tls_dir: Path | None = None, credential: str = "write"):
        if not token.strip():
            raise ValueError(f"the {credential} token is blank")
        if server_name is not None and not server_name.strip():
            raise ValueError("server_name is set but blank")
        self.url, self.timeout_s, self._token = url.rstrip("/"), timeout_s, token
        if server_name and not _check(self.url):
            raise ValueError("a server name needs an https URL")
        self._http = httpx.Client(base_url=self.url, transport=transport or sync_transport(self.url, peer, tls_dir), follow_redirects=False,
                                  event_hooks={"request": [sni_hook_sync(server_name)]} if server_name else None)

    def close(self) -> None:
        self._http.close()

    def call(self, method: str, path: str, *, body: dict | None = None, params: dict | None = None, ok=(200,)) -> tuple[int, bytes, float]:
        headers = inject_headers({"Authorization": f"Bearer {self._token}", "Accept": "application/json", "Accept-Encoding": "identity"})
        deadline = time.monotonic() + self.timeout_s
        try:
            with self._http.stream(method, path, json=body, params=params, headers=headers, timeout=self.timeout_s) as r:
                limit = MAX_BODY if r.status_code in ok else ERROR_BODY
                data = bytearray()
                for chunk in r.iter_bytes():
                    data += chunk
                    if len(data) > limit:
                        if r.status_code in ok:
                            raise IngestError("oversize", r.status_code)
                        break
                    if time.monotonic() > deadline:   # a slow-drip body cannot outlast the budget
                        raise IngestError("timeout")
                if r.status_code in ok:
                    return r.status_code, bytes(data), _retry_after(r)
                raise _refusal(r.status_code, bytes(data), _retry_after(r))
        except httpx.TimeoutException:
            raise IngestError("timeout") from None
        except httpx.HTTPError as e:
            raise IngestError("tls" if _is_tls(e) else "closed" if isinstance(e, (httpx.ReadError, httpx.RemoteProtocolError)) else "transport") from None
        except (ValueError, OSError):   # a missing or unreadable client certificate file: ours to fix
            raise IngestError("config_tls") from None

    @staticmethod
    def doc_state(raw: bytes, status: int) -> RemoteDoc:
        try:
            obj = json.loads(raw)
        except (ValueError, RecursionError):
            raise IngestError("json", status) from None
        try:
            return state_of(obj)
        except WireError:
            raise IngestError("schema", status) from None

    def put(self, doc: Doc, *, revision: int | None = None, dry_run: bool = False) -> PutResult:
        status, raw, wait = self.call("PUT", f"/v1/documents/{doc.id}", body=doc.put_json(revision), params={"dry_run": "true"} if dry_run else None, ok=(200, 202))
        if dry_run:
            try:
                if json.loads(raw).get("valid") is not True:
                    raise ValueError
            except (ValueError, AttributeError, RecursionError):
                raise IngestError("schema", status) from None
            return PutResult(status, None)
        return PutResult(status, self.doc_state(raw, status), wait)

    def delete(self, doc_id: str, reason: str = "withdrawn") -> RemoteDoc:
        status, raw, _ = self.call("DELETE", f"/v1/documents/{doc_id}", params={"reason": reason})
        return self.doc_state(raw, status)

    def get(self, doc_id: str) -> RemoteDoc | None:
        try:
            status, raw, _ = self.call("GET", f"/v1/documents/{doc_id}")
        except IngestError as e:
            if e.status == 404:
                return None
            raise
        return self.doc_state(raw, status)

    def list_documents(self, *, state: str | None = None, max_pages: int = 100) -> list[RemoteDoc]:
        """Every record, ordered by id. A cursor that repeats or runs past max_pages is an error, never an endless loop."""
        out, cursor, seen = [], None, set()
        for _ in range(max_pages):
            status, raw, _ = self.call("GET", "/v1/documents", params={k: v for k, v in (("cursor", cursor), ("state", state)) if v})
            try:
                page = json.loads(raw)
                rows, cursor = page["documents"], page.get("next")
                if not isinstance(rows, list) or not (cursor is None or isinstance(cursor, str)):
                    raise ValueError
                out += [state_of(row) for row in rows]
            except (ValueError, KeyError, TypeError, RecursionError, WireError):
                raise IngestError("schema", status) from None
            if not cursor:
                return out
            if cursor in seen:
                break
            seen.add(cursor)
        raise IngestError("too_many_pages", 200)
