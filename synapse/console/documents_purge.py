"""Purge from the console: POST /api/documents/{id}/purge (document.purge, admin only) and GET /api/documents/{id}/purge (document.read).

A purge destroys a withdrawn document at every provider that can, and hollows the host's copy. It is a separate action from a withdraw. The owner types the
document name, and the person who is signed in is the one approval: it travels inside the request and the knowledge service keeps it in its purge ledger.
A dry run (dry_run true) changes nothing and is what the screen shows before it asks for the confirm. Every string leaves through the models below."""
import json
import logging
import time
from typing import Literal

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field, StrictBool

from . import masking
from .auth import Subject, audit_off, require
from .calls_api import Stamp
from .documents_models import DOC_ID
from .errors import ApiError
from .masking import safe
from .names import approver_name
from .throttle import RateLimit

log = logging.getLogger("synapse.console")
REASONS = Literal["retention", "erasure", "legal", "mistake"]
STATES = Literal["pending", "verified", "complete", "not_held", "failed"]
PROVIDER = safe(r"[A-Za-z0-9_-]{1,40}")
CODE = safe(r"[a-z][a-z0-9_]{0,39}")
STORE = safe(r"[a-z][a-z_]{0,19}")
REFUSALS = {
    "current": "This document is still current. Withdraw it first.",
    "not_withdrawn": "Only a withdrawn document can be purged.",
    "withdraw_pending": "A provider has not confirmed the withdrawal yet. Try again when the document shows as synced.",
    "already_purged": "This document is already purged.",
    "provider_unreachable": "A provider could not be reached. Nothing was changed.",
    "not_withdrawn_remote": "A provider still holds this document as live. Nothing was changed.",
    "no_record_hash": "A provider did not give a record hash. Nothing was changed.",
    "request_id_used": "This request id was used for another document.",
}


class PurgeIn(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    reason: REASONS
    dry_run: StrictBool = False
    confirm: StrictBool = False
    confirm_id: str = ""
    purge_request_id: str | None = Field(None, pattern=r"^[A-Za-z0-9_-]{8,64}$")   # made by the screen once per confirm: a retry of the same click sends the same id


class Count(BaseModel):
    store: STORE
    count: int = Field(ge=0, le=10**9)


class DryProvider(BaseModel):
    provider: PROVIDER
    state: STATES
    purge_complete_days: int | None = Field(None, ge=0, le=3650)
    artifacts: list[Count] = Field([], max_length=12)
    editions: list[safe(r"[A-Za-z0-9_.:-]{1,100}")] = Field([], max_length=64)
    caches: list[Count] = Field([], max_length=12)
    backup_retention_days: int | None = Field(None, ge=0, le=36500)
    error: CODE | None = None


class DryHost(BaseModel):
    files: int = Field(ge=0, le=10**6)
    answers: int = Field(ge=0, le=10**9)   # logged answers that cite the document
    answers_scrubbed: bool   # true for an erasure: the spoken text of those answers is replaced


class DryRunOut(BaseModel):
    id: safe(DOC_ID.pattern)
    ready: bool
    providers: list[DryProvider] = Field(max_length=8)
    manual: list[PROVIDER] = Field(max_length=8)   # providers that cannot be sent a purge: a person removes the document there
    host: DryHost


class PurgeProvider(BaseModel):
    provider: PROVIDER
    state: STATES
    code: CODE | None = None
    stores: dict[STORE, Literal["hidden", "erased"]] = Field({}, max_length=12)
    backups_expire_on: safe(r"\d{4}-\d\d-\d\d") | None = None


class PurgeOut(BaseModel):
    id: safe(DOC_ID.pattern)
    purged: bool
    purge_request_id: safe(r"[A-Za-z0-9_-]{8,64}") | None = None
    reason: REASONS | None = None
    purged_at: Stamp = None
    providers: list[PurgeProvider] = Field(max_length=8)
    manual: list[PROVIDER] = Field(max_length=8)


masking.check_models([DryRunOut, PurgeOut])


def add_purge_routes(r: APIRouter, *, call, parse, limiter, check_id) -> None:
    purges = RateLimit(time.time, limit=3)

    @r.post("/documents/{doc_id}/purge")
    async def purge(doc_id: str, body: PurgeIn, request: Request, who: Subject = Depends(require("document.purge"))):
        check_id(doc_id)
        ctx, res = request.app.state.ctx, f"document:{doc_id}"
        if not body.dry_run and (body.confirm is not True or body.confirm_id != doc_id or not body.purge_request_id):
            raise ApiError(422, "not_confirmed", "Type the document name to confirm.")
        if (purges if not body.dry_run else limiter).full(who.sid) or not limiter.allow(who.sid):
            await audit_off(ctx, who.user.staff_id, "document.purge", res, "denied", "rate_limit")
            raise ApiError(429, "rate_limited", "Too many document actions. Try again in a minute.", headers={"Retry-After": "60"})
        if not body.dry_run:
            purges.allow(who.sid)
        what = res if not body.dry_run else f"{res}:dry_run"
        await audit_off(ctx, who.user.staff_id, "document.purge", what, "attempt", "ok")
        try:
            resp = await call(request, "POST", f"/documents/{doc_id}/purge", ok=(200, 404, 409, 422, 503),
                              json={"purge_request_id": body.purge_request_id or "dry-run-0", "reason": body.reason, "dry_run": body.dry_run,
                                    "audit_id": body.purge_request_id or "dry-run", "approved_by": approver_name(who.user)})
        except ApiError as e:
            await audit_off(ctx, who.user.staff_id, "document.purge", what, "failure", "write failed")
            raise e
        if resp.status_code != 200:
            err = _refusal(resp)
            await audit_off(ctx, who.user.staff_id, "document.purge", what, "failure", "purge_refused")
            raise err
        out = parse(DryRunOut if body.dry_run else PurgeOut, resp)
        await audit_off(ctx, who.user.staff_id, "document.purge", what if body.dry_run else f"{res}:{body.purge_request_id}", "success", "ok" if body.dry_run else "purged")
        return out

    @r.get("/documents/{doc_id}/purge")
    async def purge_status(doc_id: str, request: Request, _: Subject = Depends(require("document.read"))):
        check_id(doc_id)
        resp = await call(request, "GET", f"/documents/{doc_id}/purge")
        if resp.status_code != 200:
            raise ApiError(404, "not_found", "Nothing was found here.")
        return parse(PurgeOut, resp)


def _refusal(resp) -> ApiError:
    if resp.status_code == 404:
        return ApiError(404, "not_found", "Nothing was found here.")
    try:
        code = resp.json().get("detail")
    except (ValueError, AttributeError):
        code = None
    log.info(json.dumps({"event": "documents_purge_refused", "status": resp.status_code}))
    status = 503 if code == "provider_unreachable" or resp.status_code == 503 else 409 if resp.status_code == 409 else 422
    return ApiError(status, "purge_refused", REFUSALS.get(code, "The purge was refused. Nothing was changed."))
