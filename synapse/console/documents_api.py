"""Documents, the approved source a grounding provider ingests: GET /api/documents, GET /api/documents/{id} (document.read), POST /api/documents,
POST /api/documents/{id}/approve and DELETE /api/documents/{id} (document.approve), POST /api/documents/{id}/withdraw (document.withdraw).
Admin only. An approve that names `supersedes` (a new edition) also withdraws that document, so it needs document.withdraw
and a withdraw slot too, and writes document.withdraw rows for it. An upload may carry tags from the closed set.

An upload waits as a draft in the knowledge service. Approve adds it to the approved source; reject deletes it.
Withdraw takes an approved upload out of the source for good. Approve and withdraw need the document name typed again.
The knowledge service takes the console identity plus a write bearer of its own. Every action writes an attempt row and a result row
(the document id and a short hash, never its text). Every string leaves through the models below, masked; the file's text is never
echoed beyond the short masked preview the service sends. Any upstream failure is one fixed 503 (a withdraw whose rollback failed has its own); a write whose 200 answer is
oversized or malformed is outcome unknown, as the write probably happened.
"""
import json
import logging
import time
from dataclasses import dataclass, field

import httpx
from fastapi import APIRouter, Depends, Request
from pydantic import ValidationError

from .auth import Subject, audit_off, require
from .authz import authorize
from .documents_models import DOC_ID, ApproveIn, ConfirmIn, Detail, ItemList, ProvidersView, UploadIn, Uploaded
from .documents_purge import add_purge_routes
from .documents_sync import Drain, audit_sync
from .errors import ApiError
from .names import approver_name
from .throttle import RateLimit
from .upstream import Upstream

log = logging.getLogger("synapse.console")
MAX_RESPONSE = 512 * 1024
UNKNOWN = "The result is not known: the service did not answer in time. Check the document list before trying again."
DOWN = ("dependency_down", "Documents are not available right now. Nothing was changed.")
ROLLBACK_FAILED = ("withdrawn_needs_attention", "The document is withdrawn, but the service needs attention.")
EDITION_ROLLBACK_FAILED = ("edition_needs_attention", "Needs attention: the new edition is approved and the old one is withdrawn, but a disk error left the change unconfirmed.")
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
    "provider refused": ("A document provider would not accept this file, so nothing was stored.", "refused"),
    "provider too large": ("A document provider limits how long a document may be, and this one is over it. Nothing was stored.", "too large"),
    "provider label": ("A document provider does not accept this audience. Nothing was stored.", "refused"),
    "too many documents": ("There are too many documents waiting or approved.", "refused"),
    "timeout": ("The file took too long to read.", "refused"),
    "okf unavailable": ("No document provider offers OKF v2 right now, so nothing was stored. Upload it without OKF v2, or try again later.", "refused"),
}


@dataclass(frozen=True)
class DocumentsConfig:
    client: httpx.AsyncClient | None = None
    drain: Drain = field(default_factory=Drain)   # what the sync-log drain found; the list shows it


def upstream_503(resp, can_roll_back: bool, rolled_back_failed: tuple[str, str]) -> ApiError:
    """The 503 for a documents service that failed the change: the "needs attention" answer when its body says the rollback failed."""
    try:
        rollback_failed = can_roll_back and resp.json() == {"detail": "rollback failed"}
    except ValueError:
        rollback_failed = False
    log.warning(json.dumps({"event": "documents_upstream_failed", "status": 503, "rollback_failed": rollback_failed}))
    return ApiError(503, *(rolled_back_failed if rollback_failed else DOWN))


def fail_reason(e: ApiError) -> str:
    return {"outcome_unknown": "outcome unknown", ROLLBACK_FAILED[0]: "rollback failed"}.get(e.code, "write failed")


def build_router(cfg: DocumentsConfig) -> APIRouter:
    r = APIRouter(prefix="/api")
    limiter = RateLimit(time.time, limit=10)
    withdraws = RateLimit(time.time, limit=3)

    up = Upstream("documents_upstream_failed", "Documents are not configured on this server.", DOWN, MAX_RESPONSE, UNKNOWN)
    parse = up.parse

    async def call(request: Request, method: str, path: str, ok=(200, 404, 422), **kw) -> httpx.Response:
        return await up.call(cfg.client, request, method, path, ok, **kw)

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
        return parse(ItemList, resp) | {"sync_log": cfg.drain.state}   # from the console's own check, whatever the service sent

    @r.get("/documents/_providers")   # before /documents/{doc_id}; "_" is not in a document id
    async def list_providers(request: Request, _: Subject = Depends(require("document.read"))):
        return parse(ProvidersView, await call(request, "GET", "/documents/_providers", ok=(200,)))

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
            await audit_off(ctx, who.user.staff_id, "document.upload", res, "denied", "rate_limit")
            raise ApiError(429, "rate_limited", "Too many document actions. Try again in a minute.", headers={"Retry-After": "60"})
        await audit_off(ctx, who.user.staff_id, "document.upload", res, "attempt", "ok")
        try:
            resp = await call(request, "POST", "/documents", json=body.model_dump(exclude_defaults=True))
        except ApiError as e:
            await audit_off(ctx, who.user.staff_id, "document.upload", res, "failure", fail_reason(e))
            raise
        if resp.status_code != 200:
            err, reason = refusal(resp)
            await audit_off(ctx, who.user.staff_id, "document.upload", res, "failure", reason)
            raise err
        try:
            out = done(Uploaded, resp)
        except ApiError as e:
            await audit_off(ctx, who.user.staff_id, "document.upload", res, "failure", fail_reason(e))
            raise
        try:
            await audit_off(ctx, who.user.staff_id, "document.upload", f"{res}:{out['upload_sha256'][:16]}", "success", "ingested")
        except Exception:
            try:   # no draft without its audit row
                await call(request, "DELETE", f"/documents/{out['id']}")
            except Exception:
                log.warning(json.dumps({"event": "documents_upload_cleanup_failed"}))
            raise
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
        if old is not None and not authorize(who.user, "document.withdraw", {"owner_id": who.user.id}).allowed:
            await audit_off(ctx, who.user.staff_id, "document.withdraw", old_res, "denied", "denied")
            raise ApiError(403, "forbidden", "You are not allowed to do this.")
        if old is not None and withdraws.full(who.sid):
            await audit_off(ctx, who.user.staff_id, "document.withdraw", old_res, "denied", "rate_limit")
            raise ApiError(429, "rate_limited", "Too many withdrawals. Try again in a minute.", headers={"Retry-After": "60"})
        if not limiter.allow(who.sid):
            await audit_off(ctx, who.user.staff_id, "document.approve", res, "denied", "rate_limit")
            raise ApiError(429, "rate_limited", "Too many document actions. Try again in a minute.", headers={"Retry-After": "60"})
        if old is not None:
            withdraws.allow(who.sid)  # taken in the same step as the full() check: no await between, or two requests both pass it

        async def result(outcome: str, reason: str, sha: str = "") -> None:
            await audit_off(ctx, who.user.staff_id, "document.approve", f"{res}:{sha}" if sha else res, outcome, "approved" if outcome == "success" else reason)
            if old is not None:
                await audit_off(ctx, who.user.staff_id, "document.withdraw", old_res, outcome, "superseded" if outcome == "success" else reason)

        await audit_off(ctx, who.user.staff_id, "document.approve", res, "attempt", "ok")
        if old is not None:
            await audit_off(ctx, who.user.staff_id, "document.withdraw", old_res, "attempt", "ok")
        try:
            resp = await call(request, "POST", f"/documents/{doc_id}/approve", ok=(200, 404, 422, 503),
                              json={"approved_by": approver_name(who.user)} | ({"supersedes": old} if old else {}))
            if resp.status_code == 503:
                raise upstream_503(resp, old is not None, EDITION_ROLLBACK_FAILED)
            if resp.status_code == 200:
                out = done(Detail, resp)
                if out["id"] != doc_id or out["status"] != "approved":
                    log.warning(json.dumps({"event": "documents_upstream_failed", "error_type": "shape"}))
                    raise ApiError(503, "outcome_unknown", UNKNOWN)
        except ApiError as e:
            await result("failure", {EDITION_ROLLBACK_FAILED[0]: "rollback failed"}.get(e.code) or fail_reason(e))
            raise
        if resp.status_code != 200:
            err, reason = refusal(resp)
            await result("failure", reason)
            raise err
        await result("success", "", out["sha256"][:16])
        await audit_sync(ctx, who, doc_id, out)
        return out

    @r.post("/documents/{doc_id}/withdraw")
    async def withdraw(doc_id: str, body: ConfirmIn, request: Request, who: Subject = Depends(require("document.withdraw"))):
        check_id(doc_id)
        if body.confirm is not True or body.confirm_id != doc_id:
            raise ApiError(422, "not_confirmed", "Type the document name to confirm.")
        ctx, res = request.app.state.ctx, f"document:{doc_id}"
        if withdraws.full(who.sid):
            await audit_off(ctx, who.user.staff_id, "document.withdraw", res, "denied", "rate_limit")
            raise ApiError(429, "rate_limited", "Too many withdrawals. Try again in a minute.", headers={"Retry-After": "60"})
        if not limiter.allow(who.sid):
            await audit_off(ctx, who.user.staff_id, "document.withdraw", res, "denied", "rate_limit")
            raise ApiError(429, "rate_limited", "Too many document actions. Try again in a minute.", headers={"Retry-After": "60"})
        withdraws.allow(who.sid)
        await audit_off(ctx, who.user.staff_id, "document.withdraw", res, "attempt", "ok")
        try:
            resp = await call(request, "POST", f"/documents/{doc_id}/withdraw", ok=(200, 404, 422, 503), json={"withdrawn_by": approver_name(who.user)})
            if resp.status_code == 503:
                raise upstream_503(resp, True, ROLLBACK_FAILED)
            if resp.status_code == 200:
                out = done(Detail, resp)
                if out["id"] != doc_id or out["status"] != "withdrawn":
                    log.warning(json.dumps({"event": "documents_upstream_failed", "error_type": "shape"}))
                    raise ApiError(503, "outcome_unknown", UNKNOWN)
        except ApiError as e:
            await audit_off(ctx, who.user.staff_id, "document.withdraw", res, "failure", fail_reason(e))
            raise
        if resp.status_code != 200:
            err, reason = refusal(resp)
            await audit_off(ctx, who.user.staff_id, "document.withdraw", res, "failure", reason)
            raise err
        await audit_off(ctx, who.user.staff_id, "document.withdraw", f"{res}:{out['sha256'][:16]}", "success", "withdrawn")
        await audit_sync(ctx, who, doc_id, out)
        return out

    @r.delete("/documents/{doc_id}")
    async def reject(doc_id: str, request: Request, who: Subject = Depends(require("document.approve"))):
        check_id(doc_id)
        ctx, res = request.app.state.ctx, f"document:{doc_id}"
        if not limiter.allow(who.sid):
            await audit_off(ctx, who.user.staff_id, "document.reject", res, "denied", "rate_limit")
            raise ApiError(429, "rate_limited", "Too many document actions. Try again in a minute.", headers={"Retry-After": "60"})
        await audit_off(ctx, who.user.staff_id, "document.reject", res, "attempt", "ok")
        try:
            resp = await call(request, "DELETE", f"/documents/{doc_id}")
        except ApiError as e:
            await audit_off(ctx, who.user.staff_id, "document.reject", res, "failure", fail_reason(e))
            raise
        if resp.status_code != 200:
            err, reason = refusal(resp)
            await audit_off(ctx, who.user.staff_id, "document.reject", res, "failure", reason)
            raise err
        try:
            confirmed = resp.json() == {"rejected": True}
        except ValueError:
            confirmed = False
        if not confirmed:
            await audit_off(ctx, who.user.staff_id, "document.reject", res, "failure", "outcome unknown")
            raise ApiError(503, "outcome_unknown", UNKNOWN)
        await audit_off(ctx, who.user.staff_id, "document.reject", res, "success", "rejected")
        return {"rejected": True}

    add_purge_routes(r, call=call, up=up, done=done, fail_reason=fail_reason, limiter=limiter, check_id=check_id)
    return r
