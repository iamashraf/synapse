"""Purge from the console: POST /api/documents/{id}/purge (document.purge, admin only) and GET /api/documents/{id}/purge (document.read).

A purge destroys a withdrawn document at every provider that can, and hollows the host's copy. It is a separate action from a withdraw. The owner types the
document name, and the person who is signed in is the one approval: it travels inside the request and the knowledge service keeps it in its purge ledger.
A dry run (dry_run true) changes nothing and is what the screen shows before it asks for the confirm. Every string leaves through the models below."""
import json
import logging
import time
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Request
from pydantic import AliasChoices, BaseModel, ConfigDict, Field, StrictBool

from . import masking
from .auth import Subject, audit_off, require
from .calls_api import Stamp
from .documents_models import DOC_ID
from .errors import ApiError
from .masking import safe
from .names import approver_name
from .throttle import RateLimit
from .upstream import Upstream

log = logging.getLogger("synapse.console")
REASONS = Literal["retention", "erasure", "legal", "mistake"]
STATES = Literal["pending", "verified", "complete", "not_held", "failed"]
PROVIDER = safe(r"[A-Za-z0-9_-]{1,40}")
CODE = safe(r"[a-z][a-z0-9_]{0,39}")
STORE = safe(r"[a-z][a-z_]{0,19}")
DAYS = Annotated[int, Field(ge=0, le=36500)]   # one bound for the provider's window and its backups: they are the same number
DRY_ID = "dry-run-0"   # the knowledge service wants an id on a dry run and makes its own
REFUSALS = {
    "current": "This document is still current. Withdraw it first.",
    "not_withdrawn": "Only a withdrawn document can be purged.",
    "withdraw_pending": "A provider has not confirmed the withdrawal yet. Try again when the document shows as synced.",
    "already_purged": "This document is already purged.",
    "provider_unreachable": "A provider could not be reached. Nothing was changed.",
    "not_withdrawn_remote": "A provider does not hold this document as withdrawn or replaced yet. Nothing was changed.",
    "supersede_pending": "A provider still serves the replaced edition as current. Try again when it shows as synced.",
    "no_record_hash": "A provider did not give a record hash. Nothing was changed.",
    "sync_conflict": "A provider holds this replaced edition because of a sync conflict. A person has to resolve it first. Nothing was changed.",
    "request_id_used": "This request id was already used for a different purge.",
}


class PurgeIn(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    reason: REASONS
    dry_run: StrictBool = False
    confirm: StrictBool = False
    confirm_id: str = Field("", max_length=41)
    purge_request_id: str | None = Field(None, pattern=r"^[A-Za-z0-9_-]{8,64}$")   # made by the screen once per confirm: a retry of the same click sends the same id


class Count(BaseModel):
    store: STORE
    count: int = Field(ge=0, le=10**9)


class DryProvider(BaseModel):
    provider: PROVIDER
    state: STATES
    purge_complete_days: DAYS | None = None
    artifacts: list[Count] = Field([], max_length=12)
    editions: list[safe(r"[A-Za-z0-9_.:-]{1,100}")] = Field([], max_length=64)
    caches: list[Count] = Field([], max_length=12)
    backup_retention_days: DAYS | None = None
    error: CODE | None = None


class DryHost(BaseModel):
    files: int = Field(ge=0, le=10**6)
    answers: int = Field(ge=0, le=10**9)   # logged answers that cite the document
    scrubbed_answers: bool   # true for an erasure: the spoken text of those answers is replaced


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
    overdue: bool = False   # the provider is past its purge_complete_days and the purge is not complete


class PurgeOut(BaseModel):
    id: safe(DOC_ID.pattern)
    purged: bool
    purge_request_id: safe(r"[A-Za-z0-9_-]{8,64}") | None = None
    reason: REASONS | None = None
    purged_at: Stamp = Field(None, validation_alias=AliasChoices("purged_at", "requested_at"))   # the knowledge service sends requested_at: the time the purge was asked for, not when a provider finished
    replayed: bool = False   # the request id was already known: this is the stored answer, not a new purge
    providers: list[PurgeProvider] = Field(max_length=8)
    manual: list[PROVIDER] = Field(max_length=8)


masking.check_models([DryRunOut, PurgeOut])


def add_purge_routes(r: APIRouter, *, call, up: Upstream, done, fail_reason, limiter, check_id) -> None:
    purges = RateLimit(time.time, limit=3)
    dries = RateLimit(time.time, limit=30)   # a dry run runs on every reason change, so it has its own budget and never spends the real purge's

    @r.post("/documents/{doc_id}/purge", response_model=DryRunOut | PurgeOut)
    async def purge(doc_id: str, body: PurgeIn, request: Request, who: Subject = Depends(require("document.purge"))):
        check_id(doc_id)
        ctx, res = request.app.state.ctx, f"document:{doc_id}"
        dry = body.dry_run
        if not dry and (body.confirm is not True or body.confirm_id != doc_id or not body.purge_request_id):
            raise ApiError(422, "not_confirmed", "Type the document name to confirm.")
        if not dries.allow(who.sid) if dry else purges.full(who.sid) or not limiter.allow(who.sid):
            await audit_off(ctx, who.user.staff_id, "document.purge", res, "denied", "rate_limit")
            raise ApiError(429, "rate_limited", "Too many document actions. Try again in a minute.", headers={"Retry-After": "60"})
        if not dry:
            purges.allow(who.sid)
        what = f"{res}:dry_run" if dry else res
        await audit_off(ctx, who.user.staff_id, "document.purge", what, "attempt", "ok")
        refused: tuple[ApiError, str] | None = None
        try:
            resp = await call(request, "POST", f"/documents/{doc_id}/purge", ok=(200, 404, 409, 422, 503),
                              json={"purge_request_id": body.purge_request_id or DRY_ID, "reason": body.reason, "dry_run": dry,
                                    "audit_id": body.purge_request_id or DRY_ID, "approved_by": approver_name(who.user)})
            if resp.status_code == 200:
                # a real purge whose answer is off: it probably happened, so never "nothing was changed"
                out = up.parse(DryRunOut, resp) if dry else done(PurgeOut, resp)
                if out["id"] != doc_id or not (dry or out["purged"]):
                    raise ApiError(503, *up.down) if dry else ApiError(503, "outcome_unknown", up.unknown)
            else:
                refused = _refusal(resp)
        except ApiError as e:
            await audit_off(ctx, who.user.staff_id, "document.purge", what, "failure", fail_reason(e))
            raise
        if refused is not None:
            await audit_off(ctx, who.user.staff_id, "document.purge", what, "failure", refused[1])
            raise refused[0]
        if not dry and out["replayed"]:   # the first answer already wrote the success row: a retry of one purge is not a second purge
            return out
        await audit_off(ctx, who.user.staff_id, "document.purge", what if dry else f"{res}:{body.purge_request_id}", "success", "ok" if dry else f"purged_{body.reason}")
        return out

    @r.get("/documents/{doc_id}/purge", response_model=PurgeOut)
    async def purge_status(doc_id: str, request: Request, _: Subject = Depends(require("document.read"))):
        check_id(doc_id)
        resp = await call(request, "GET", f"/documents/{doc_id}/purge")
        if resp.status_code != 200:
            raise ApiError(404, "not_found", "Nothing was found here.")
        out = up.parse(PurgeOut, resp)
        if out["id"] != doc_id:   # the service answered for another document: never show it
            raise ApiError(503, *up.down)
        return out


def _refusal(resp) -> tuple[ApiError, str]:
    """(the error to raise, the audit reason) for a knowledge answer that is not a 200."""
    if resp.status_code == 404:
        return ApiError(404, "not_found", "Nothing was found here."), "not found"
    try:
        detail = resp.json().get("detail")
    except (ValueError, AttributeError):
        detail = None
    code = detail if isinstance(detail, str) else None   # a validation 422 sends a list
    log.info(json.dumps({"event": "documents_purge_refused", "status": resp.status_code}))
    down = code == "provider_unreachable" or resp.status_code == 503
    status = 503 if down else 409 if resp.status_code == 409 else 422
    return ApiError(status, "purge_refused", REFUSALS.get(code, "The purge was refused. Nothing was changed.")), "provider_unreachable" if down else "purge_refused"
