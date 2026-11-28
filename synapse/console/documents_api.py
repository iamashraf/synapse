"""Documents for the retrieval index: GET /api/documents, GET /api/documents/{id} (document.read), POST /api/documents,
POST /api/documents/{id}/approve and DELETE /api/documents/{id} (document.approve), POST /api/documents/{id}/withdraw (document.withdraw).
Admin only. An approve that names `supersedes` (a new edition, ADR 0112) also withdraws that document, so it needs document.withdraw
and a withdraw slot too, and writes document.withdraw rows for it. An upload may carry tags from the closed set (ADR 0111).

An upload waits as a draft in the knowledge service, which does not retrieve it. Approve makes it retrievable; reject deletes it.
Withdraw takes an approved upload out of retrieval for good. Approve and withdraw need the document name typed again.
The knowledge service takes the console identity plus a write bearer of its own. Every action writes an attempt row and a result row
(the document id and a short hash, never its text). Every string leaves through the models below, masked; the file's text is never
echoed beyond the short masked preview the service sends. Any upstream failure is one fixed 503 (a withdraw whose rollback failed has its own); a write whose 200 answer is
oversized or malformed is outcome unknown, as the write probably happened.
"""
import json
import logging
import re
import time
from dataclasses import dataclass
from typing import Annotated, Literal

import httpx
from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field, StrictBool, ValidationError

from synapse.tracing import inject_headers
from . import masking
from .auth import Subject, audit, require
from .authz import authorize
from .calls_api import Stamp, _trace
from .errors import ApiError
from .masking import DocMasked, safe
from .names import APPROVER, approver_name
from .throttle import RateLimit

log = logging.getLogger("synapse.console")
DOC_ID = re.compile(r"[a-z][a-z0-9-]{0,40}")
NAME = re.compile(r"[a-z][a-z0-9-]{0,40}\.(pdf|docx|md|txt)")
MAX_UPLOAD = 2_000_000   # the knowledge service's cap on the decoded file
MAX_BODY = MAX_UPLOAD * 4 // 3 + 4096
MAX_RESPONSE = 512 * 1024
UNKNOWN = "The result is not known: the service did not answer in time. Check the document list before trying again."
DOWN = ("dependency_down", "Documents are not available right now. Nothing was changed.")
# knowledge's 503 `rollback failed`: the withdraw happened but the index could not be rebuilt
ROLLBACK_FAILED = ("withdrawn_needs_attention", "The document is withdrawn, but the service needs attention.")
EDITION_ROLLBACK_FAILED = ("edition_needs_attention", "Needs attention: the new edition is approved but not live until the index rebuilds. The old one is withdrawn.")
# the knowledge service's closed tag set (synapse/knowledge/passages.py DOMAIN_TAGS; a test keeps them equal)
TAGS = ("accounts", "cards", "fees", "international", "lending", "mortgages", "offers", "payments", "savings", "service")
Tag = Literal[TAGS]
# what the knowledge service may refuse with -> (the person's message, the registered audit reason)
REFUSALS = {
    "invalid name": ("The file name must be lowercase letters, digits and dashes, start with a letter, and end in .pdf, .docx, .md or .txt.", "invalid name"),
    "unsupported type": ("Only .pdf, .docx, .md and .txt files are accepted.", "unsupported type"),
    "too large": ("The file is too large.", "too large"),
    "too many pages": ("The PDF has too many pages.", "too many pages"),
    "archive too large": ("The file is too large once unpacked.", "archive too large"),
    "encrypted": ("The file is encrypted.", "encrypted"),
    "corrupt": ("The file could not be read.", "corrupt"),
    "invalid document": ("The document was refused: check its title and headings. A heading may not hold an identifier that is not in the file name.", "invalid document"),
    "already exists": ("A document with this name already exists.", "already exists"),
    "in use": ("Another document points to this one as its replacement. Withdraw or change that document first.", "in use"),
    "too many documents": ("There are too many documents waiting or approved.", "refused"),
    "timeout": ("The file took too long to read.", "refused"),
}


@dataclass(frozen=True)
class DocumentsConfig:
    client: httpx.AsyncClient | None = None   # to the knowledge service, with the write bearer; None: not configured, the routes answer 503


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
    supersedes: str | None = Field(None, pattern=f"^(?:{DOC_ID.pattern})$")   # the approved upload this draft replaces


class Item(BaseModel):
    id: safe(DOC_ID.pattern)
    title: DocMasked
    audience: Literal["public", "verified"]
    effective_date: safe(r"\d{4}-\d\d-\d\d")
    chars: int = Field(ge=0, le=10**8)
    sha256: safe(r"[0-9a-f]{64}")
    status: Literal["draft", "approved", "withdrawn"]
    builtin: bool
    tags: list[Tag] = Field([], max_length=len(TAGS))   # an older knowledge service sends none


class Detail(Item):
    approved_by: safe(APPROVER.pattern)
    sections: int = Field(ge=0, le=10**6)
    preview: DocMasked
    withdrawn_by: safe(APPROVER.pattern) | None = None
    withdrawn_at: Stamp = None
    superseded_by: safe(DOC_ID.pattern) | None = None   # a withdrawn document: the edition that replaced it


class Uploaded(Detail):
    upload_sha256: safe(r"[0-9a-f]{64}")
    upload_bytes: int = Field(ge=0, le=MAX_UPLOAD)


class ItemList(BaseModel):
    documents: list[Item] = Field(max_length=1000)


masking.check_models([ItemList, Detail, Uploaded])


def fail_reason(e: ApiError) -> str:
    return {"outcome_unknown": "outcome unknown", ROLLBACK_FAILED[0]: "rollback failed"}.get(e.code, "write failed")


def build_router(cfg: DocumentsConfig) -> APIRouter:
    r = APIRouter(prefix="/api")
    limiter = RateLimit(time.time, limit=10)   # every document write together: 10 a minute per session (under the app-wide 30)
    withdraws = RateLimit(time.time, limit=3)  # an irreversible act: also 3 withdrawals a minute per session

    async def call(request: Request, method: str, path: str, ok=(200, 404, 422), **kw) -> httpx.Response:
        if cfg.client is None:
            raise ApiError(503, "not_configured", "Documents are not configured on this server.")
        try:
            with _trace(request):
                resp = await cfg.client.request(method, path, headers=inject_headers({}), **kw)
        except httpx.HTTPError as e:
            log.warning(json.dumps({"event": "documents_upstream_failed", "error_type": type(e).__name__}))
            if method != "GET" and isinstance(e, httpx.TimeoutException):   # the service may have finished after we gave up
                raise ApiError(503, "outcome_unknown", UNKNOWN) from None
            raise ApiError(503, *DOWN) from None
        if resp.status_code not in ok or len(resp.content) > MAX_RESPONSE:
            log.warning(json.dumps({"event": "documents_upstream_failed", "status": resp.status_code}))
            if method != "GET" and resp.status_code == 200:   # the service said done: the write probably happened
                raise ApiError(503, "outcome_unknown", UNKNOWN)
            raise ApiError(503, *DOWN)
        return resp

    def parse(model, resp: httpx.Response):
        try:
            return model.model_validate(resp.json()).model_dump()
        except (ValueError, ValidationError):
            log.warning(json.dumps({"event": "documents_upstream_failed", "error_type": "shape"}))
            raise ApiError(503, *DOWN) from None

    def done(model, resp: httpx.Response):
        """A write's 200 body; one that is malformed means the write probably happened, so it is outcome_unknown, never 'nothing changed'."""
        try:
            return model.model_validate(resp.json()).model_dump()
        except (ValueError, ValidationError):
            log.warning(json.dumps({"event": "documents_upstream_failed", "error_type": "shape"}))
            raise ApiError(503, "outcome_unknown", UNKNOWN) from None

    def refusal(resp: httpx.Response) -> tuple[ApiError, str]:
        """(the error to raise, the audit reason) for a 404 or 422 answer."""
        if resp.status_code == 404:
            return ApiError(404, "not_found", "Nothing was found here."), "not found"
        try:
            reason = resp.json().get("detail")
        except (ValueError, AttributeError):
            reason = None
        message, audit_reason = REFUSALS.get(reason, ("The document was refused.", "refused"))
        return ApiError(422, "document_refused", message), audit_reason

    def check_id(doc_id: str) -> None:
        if not DOC_ID.fullmatch(doc_id):
            raise ApiError(404, "not_found", "Nothing was found here.")

    @r.get("/documents")
    async def list_documents(request: Request, _: Subject = Depends(require("document.read"))):
        resp = await call(request, "GET", "/documents")
        return parse(ItemList, resp)

    @r.get("/documents/{doc_id}")
    async def get_document(doc_id: str, request: Request, _: Subject = Depends(require("document.read"))):
        check_id(doc_id)
        resp = await call(request, "GET", f"/documents/{doc_id}")
        if resp.status_code != 200:
            raise ApiError(404, "not_found", "Nothing was found here.")
        out = parse(Detail, resp)
        if out["id"] != doc_id:   # the service answered for another document: never show it
            raise ApiError(503, *DOWN)
        return out

    @r.post("/documents")
    async def upload(body: UploadIn, request: Request, who: Subject = Depends(require("document.approve"))):
        ctx, res = request.app.state.ctx, f"document:{body.filename.rsplit('.', 1)[0]}"
        if not limiter.allow(who.sid):
            audit(ctx, who.user.id, "document.upload", res, "denied", "rate_limit")
            raise ApiError(429, "rate_limited", "Too many document actions. Try again in a minute.", headers={"Retry-After": "60"})
        audit(ctx, who.user.id, "document.upload", res, "attempt", "ok")
        try:
            resp = await call(request, "POST", "/documents", json=body.model_dump(exclude_defaults=True))
        except ApiError as e:
            audit(ctx, who.user.id, "document.upload", res, "failure", fail_reason(e))
            raise
        if resp.status_code != 200:
            err, reason = refusal(resp)
            audit(ctx, who.user.id, "document.upload", res, "failure", reason)
            raise err
        try:
            out = done(Uploaded, resp)
        except ApiError as e:
            audit(ctx, who.user.id, "document.upload", res, "failure", fail_reason(e))
            raise
        audit(ctx, who.user.id, "document.upload", f"{res}:{out['upload_sha256'][:16]}", "success", "ingested")
        return out

    @r.post("/documents/{doc_id}/approve")
    async def approve(doc_id: str, body: ApproveIn, request: Request, who: Subject = Depends(require("document.approve"))):
        check_id(doc_id)
        if body.confirm is not True or body.confirm_id != doc_id:
            raise ApiError(422, "not_confirmed", "Type the document name to confirm.")
        old = body.supersedes
        if old == doc_id:
            raise ApiError(422, "invalid_request", "A document cannot replace itself.")
        ctx, res, old_res = request.app.state.ctx, f"document:{doc_id}", f"document:{old}"
        if old is not None and not authorize(who.user, "document.withdraw", {"owner_id": who.user.id}).allowed:   # an edition withdraws the old one
            audit(ctx, who.user.id, "document.withdraw", old_res, "denied", "denied")
            raise ApiError(403, "forbidden", "You are not allowed to do this.")
        if old is not None and withdraws.full(who.sid):   # as withdraw: checked before either limit is spent
            audit(ctx, who.user.id, "document.withdraw", old_res, "denied", "rate_limit")
            raise ApiError(429, "rate_limited", "Too many withdrawals. Try again in a minute.", headers={"Retry-After": "60"})
        if not limiter.allow(who.sid):
            audit(ctx, who.user.id, "document.approve", res, "denied", "rate_limit")
            raise ApiError(429, "rate_limited", "Too many document actions. Try again in a minute.", headers={"Retry-After": "60"})

        def result(outcome: str, reason: str, sha: str = "") -> None:
            audit(ctx, who.user.id, "document.approve", f"{res}:{sha}" if sha else res, outcome, "approved" if outcome == "success" else reason)
            if old is not None:
                audit(ctx, who.user.id, "document.withdraw", old_res, outcome, "superseded" if outcome == "success" else reason)

        audit(ctx, who.user.id, "document.approve", res, "attempt", "ok")
        if old is not None:
            withdraws.allow(who.sid)
            audit(ctx, who.user.id, "document.withdraw", old_res, "attempt", "ok")
        try:
            resp = await call(request, "POST", f"/documents/{doc_id}/approve", ok=(200, 404, 422, 503),
                              json={"approved_by": approver_name(who.user)} | ({"supersedes": old} if old else {}))
            if resp.status_code == 503:
                try:
                    rollback_failed = old is not None and resp.json() == {"detail": "rollback failed"}
                except ValueError:
                    rollback_failed = False
                log.warning(json.dumps({"event": "documents_upstream_failed", "status": 503, "rollback_failed": rollback_failed}))
                raise ApiError(503, *(EDITION_ROLLBACK_FAILED if rollback_failed else DOWN))
            if resp.status_code == 200:
                out = done(Detail, resp)
                if out["id"] != doc_id or out["status"] != "approved":   # as withdraw: never report another document's state as this one's
                    log.warning(json.dumps({"event": "documents_upstream_failed", "error_type": "shape"}))
                    raise ApiError(503, "outcome_unknown", UNKNOWN)
        except ApiError as e:
            result("failure", {EDITION_ROLLBACK_FAILED[0]: "rollback failed"}.get(e.code) or fail_reason(e))
            raise
        if resp.status_code != 200:
            err, reason = refusal(resp)
            result("failure", reason)
            raise err
        result("success", "", out["sha256"][:16])
        return out

    @r.post("/documents/{doc_id}/withdraw")
    async def withdraw(doc_id: str, body: ConfirmIn, request: Request, who: Subject = Depends(require("document.withdraw"))):
        check_id(doc_id)
        if body.confirm is not True or body.confirm_id != doc_id:
            raise ApiError(422, "not_confirmed", "Type the document name to confirm.")
        ctx, res = request.app.state.ctx, f"document:{doc_id}"
        if withdraws.full(who.sid):   # checked before either is spent: a refusal by one never uses a slot of the other
            audit(ctx, who.user.id, "document.withdraw", res, "denied", "rate_limit")
            raise ApiError(429, "rate_limited", "Too many withdrawals. Try again in a minute.", headers={"Retry-After": "60"})
        if not limiter.allow(who.sid):
            audit(ctx, who.user.id, "document.withdraw", res, "denied", "rate_limit")
            raise ApiError(429, "rate_limited", "Too many document actions. Try again in a minute.", headers={"Retry-After": "60"})
        withdraws.allow(who.sid)
        audit(ctx, who.user.id, "document.withdraw", res, "attempt", "ok")
        try:
            resp = await call(request, "POST", f"/documents/{doc_id}/withdraw", ok=(200, 404, 422, 503), json={"withdrawn_by": approver_name(who.user)})
            if resp.status_code == 503:
                try:
                    rollback_failed = resp.json() == {"detail": "rollback failed"}
                except ValueError:
                    rollback_failed = False
                log.warning(json.dumps({"event": "documents_upstream_failed", "status": 503, "rollback_failed": rollback_failed}))
                raise ApiError(503, *(ROLLBACK_FAILED if rollback_failed else DOWN))
            if resp.status_code == 200:
                out = done(Detail, resp)
                if out["id"] != doc_id or out["status"] != "withdrawn":
                    log.warning(json.dumps({"event": "documents_upstream_failed", "error_type": "shape"}))
                    raise ApiError(503, "outcome_unknown", UNKNOWN)
        except ApiError as e:
            audit(ctx, who.user.id, "document.withdraw", res, "failure", fail_reason(e))
            raise
        if resp.status_code != 200:
            err, reason = refusal(resp)
            audit(ctx, who.user.id, "document.withdraw", res, "failure", reason)
            raise err
        audit(ctx, who.user.id, "document.withdraw", f"{res}:{out['sha256'][:16]}", "success", "withdrawn")
        return out

    @r.delete("/documents/{doc_id}")
    async def reject(doc_id: str, request: Request, who: Subject = Depends(require("document.approve"))):
        check_id(doc_id)
        ctx, res = request.app.state.ctx, f"document:{doc_id}"
        if not limiter.allow(who.sid):
            audit(ctx, who.user.id, "document.reject", res, "denied", "rate_limit")
            raise ApiError(429, "rate_limited", "Too many document actions. Try again in a minute.", headers={"Retry-After": "60"})
        audit(ctx, who.user.id, "document.reject", res, "attempt", "ok")
        try:
            resp = await call(request, "DELETE", f"/documents/{doc_id}")
        except ApiError as e:
            audit(ctx, who.user.id, "document.reject", res, "failure", fail_reason(e))
            raise
        if resp.status_code != 200:
            err, reason = refusal(resp)
            audit(ctx, who.user.id, "document.reject", res, "failure", reason)
            raise err
        try:
            confirmed = resp.json() == {"rejected": True}
        except ValueError:
            confirmed = False
        if not confirmed:   # the service said 200: the reject probably happened
            audit(ctx, who.user.id, "document.reject", res, "failure", "outcome unknown")
            raise ApiError(503, "outcome_unknown", UNKNOWN)
        audit(ctx, who.user.id, "document.reject", res, "success", "rejected")
        return {"rejected": True}

    return r
