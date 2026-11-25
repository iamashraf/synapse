"""Documents for the retrieval index: GET /api/documents, GET /api/documents/{id} (document.read), POST /api/documents,
POST /api/documents/{id}/approve and DELETE /api/documents/{id} (document.approve), POST /api/documents/{id}/withdraw (document.withdraw).
Admin only.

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
from .calls_api import Stamp, _trace
from .errors import ApiError
from .masking import Masked, safe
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


class ConfirmIn(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    confirm: StrictBool
    confirm_id: str


class Item(BaseModel):
    id: safe(DOC_ID.pattern)
    title: Masked
    audience: Literal["public", "verified"]
    effective_date: safe(r"\d{4}-\d\d-\d\d")
    chars: int = Field(ge=0, le=10**8)
    sha256: safe(r"[0-9a-f]{64}")
    status: Literal["draft", "approved", "withdrawn"]
    builtin: bool


class Detail(Item):
    approved_by: safe(APPROVER.pattern)
    sections: int = Field(ge=0, le=10**6)
    preview: Masked
    withdrawn_by: safe(APPROVER.pattern) | None = None
    withdrawn_at: Stamp = None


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
            resp = await call(request, "POST", "/documents", json=body.model_dump())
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
    async def approve(doc_id: str, body: ConfirmIn, request: Request, who: Subject = Depends(require("document.approve"))):
        check_id(doc_id)
        if body.confirm is not True or body.confirm_id != doc_id:
            raise ApiError(422, "not_confirmed", "Type the document name to confirm.")
        ctx, res = request.app.state.ctx, f"document:{doc_id}"
        if not limiter.allow(who.sid):
            audit(ctx, who.user.id, "document.approve", res, "denied", "rate_limit")
            raise ApiError(429, "rate_limited", "Too many document actions. Try again in a minute.", headers={"Retry-After": "60"})
        audit(ctx, who.user.id, "document.approve", res, "attempt", "ok")
        try:
            resp = await call(request, "POST", f"/documents/{doc_id}/approve", json={"approved_by": approver_name(who.user)})
            if resp.status_code == 200:
                out = done(Detail, resp)
        except ApiError as e:
            audit(ctx, who.user.id, "document.approve", res, "failure", fail_reason(e))
            raise
        if resp.status_code != 200:
            err, reason = refusal(resp)
            audit(ctx, who.user.id, "document.approve", res, "failure", reason)
            raise err
        audit(ctx, who.user.id, "document.approve", f"{res}:{out['sha256'][:16]}", "success", "approved")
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
