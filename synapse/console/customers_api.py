"""POST /api/customers/locks and /api/customers/unlock: supervisor only (customers.unlock).

The lock read forwards to call-state's `GET /staff/customers/{id}/locks` (two booleans; an unknown id reads as not locked),
and the unlock to `POST /admin/customers/{id}/pin_unlock` or `/dob_unlock`. The id travels in the body, never the console URL.
An unlock needs `confirm: true` and the id typed a second time. Per session: 10 reads and 3 unlocks a minute.
The customer id goes upstream and nowhere else: not echoed (only a two-digit tail), not logged, and the audit row names the
customer by its opaque ref (customer:cus_..., or customer:unknown), looked up in call-state's ref store first.
The unlock names the supervisor upstream; call-state refuses one who handled a call of this customer.

POST /api/customers/resolve (audit.read): an audit row's ref back to the person, for the roles that read the audit log.
Each resolve writes its own audit row (the ref, never the answer); 10 a minute per session.
"""
import json
import logging
import re
import time
from typing import Literal

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field, StrictBool, ValidationError, model_validator

from .agent_api import SENT
from .auth import Subject, audit_off, require
from .calls_api import _trace
from .callstate_client import CallStateDown, NotConfigured, Refused
from .errors import ApiError
from .throttle import RateLimit

log = logging.getLogger("synapse.console")
ACTION = "customers.unlock"
CUSTOMER_ID = r"^C[0-9]{4}$"
SENT_UNLOCK = SENT | {"WriteTimeout"}  # transport causes after (part of) the unlock request went out
REF = r"^cus_[a-z]{30}$"  # synapse.callstate.customer_refs


async def customer_resource(client, cid: str) -> str:
    """The audit resource for a typed bank id: its opaque ref, or customer:unknown. Raises CallStateDown when the store is unreachable."""
    ref = ((await client.customer_ref({"customer_id": cid})) or {}).get("ref")
    return f"customer:{ref}" if isinstance(ref, str) and re.fullmatch(REF, ref) else "customer:unknown"


class ResolveIn(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    ref: str = Field(pattern=REF)


class ResolveOut(BaseModel):
    model_config = ConfigDict(strict=True)
    ref: str
    customer_id: str | None = Field(pattern=CUSTOMER_ID)  # None once erased
    display_name: str | None = Field(max_length=64)
    status: Literal["active", "erased"]


class LocksIn(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    customer_id: str = Field(pattern=CUSTOMER_ID)


class UnlockIn(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    customer_id: str = Field(pattern=CUSTOMER_ID)
    kind: Literal["pin", "dob"]
    confirm: StrictBool
    confirm_customer_id: str

    @model_validator(mode="after")
    def _confirmed(self):
        if self.confirm is not True or self.confirm_customer_id != self.customer_id:
            raise ValueError("not confirmed")  # one fixed message: the 422 never carries the input
        return self


class LocksOut(BaseModel):
    model_config = ConfigDict(strict=True)
    customer: str  # masked tail, e.g. "C**34"
    pin_locked: bool
    dob_locked: bool


class UnlockOut(BaseModel):
    model_config = ConfigDict(strict=True)
    customer: str
    kind: Literal["pin", "dob"]
    unlocked: bool


def build_router(calls) -> APIRouter:
    logging.getLogger("httpx").setLevel(logging.WARNING)  # its INFO lines carry the upstream path (the customer id)
    r = APIRouter(prefix="/api/customers")
    client = calls.client
    # per session, both below the app's 30 so these messages are the ones seen; reads never spend the unlocks
    locks_limiter, unlock_limiter = RateLimit(time.time, limit=10), RateLimit(time.time, limit=3)

    def unavailable(e: Exception) -> ApiError:
        log.warning(json.dumps({"event": "customer_locks_upstream_failed", "error_type": type(e).__name__}))
        if isinstance(e, NotConfigured):
            return ApiError(503, "not_configured", "Customer locks are not configured on this server.")
        return ApiError(503, "dependency_down", "The lock service is not available right now. Nothing was confirmed.")

    async def gate(request: Request, who: Subject, action: str, cid: str, limiter: RateLimit, words: str) -> tuple:
        ctx = request.app.state.ctx
        if client is None:
            raise unavailable(NotConfigured("missing"))
        if not limiter.allow(who.sid):
            await audit_off(ctx, who.user.id, action, "customer:unresolved", "denied", "rate_limit")  # throttled: no lookup
            raise ApiError(429, "rate_limited", f"Too many {words}. Try again in a minute.", headers={"Retry-After": "60"})
        try:
            with _trace(request):
                res = await customer_resource(client, cid)
        except CallStateDown as e:
            await audit_off(ctx, who.user.id, action, "customer:unresolved", "failure", "call_state_unavailable")
            raise unavailable(e) from None
        return ctx, res, f"C**{cid[-2:]}"

    @r.post("/locks", response_model=LocksOut)
    async def locks(body: LocksIn, request: Request, who: Subject = Depends(require(ACTION))):
        ctx, res, tail = await gate(request, who, "customer.locks_read", body.customer_id, locks_limiter, "lock checks")
        try:
            with _trace(request):
                raw = await client.customer_locks(body.customer_id)
            out = LocksOut.model_validate({"customer": tail, "pin_locked": raw["pin_locked"], "dob_locked": raw["dob_locked"]})
        except (CallStateDown, ValidationError, KeyError, TypeError) as e:  # a read changed nothing: always "not available"
            await audit_off(ctx, who.user.id, "customer.locks_read", res, "failure", "call_state_unavailable")
            raise unavailable(e) from None
        await audit_off(ctx, who.user.id, "customer.locks_read", res, "success", "ok")
        return out

    @r.post("/unlock", response_model=UnlockOut)
    async def unlock(body: UnlockIn, request: Request, who: Subject = Depends(require(ACTION))):
        ctx, res, tail = await gate(request, who, "customer.unlock", body.customer_id, unlock_limiter, "unlocks")
        await audit_off(ctx, who.user.id, "customer.unlock", res, "attempt", "ok")
        try:
            with _trace(request):
                raw = await client.unlock(body.customer_id, body.kind, who.user.name)
            out = UnlockOut.model_validate({"customer": tail, "kind": body.kind, "unlocked": raw["unlocked"]})
        except Refused as e:  # call-state's own refusal body: it answered before lifting anything
            if e.code == "separation_of_duties":
                await audit_off(ctx, who.user.id, "customer.unlock", res, "refused", "own_call_unlock")
                raise ApiError(403, "separation_of_duties", "You handled a call of this customer, so another supervisor must unlock it.") from None
            await audit_off(ctx, who.user.id, "customer.unlock", res, "failure", "call_state_unavailable")
            raise unavailable(NotConfigured("rejected") if e.status in (401, 403) else e) from None
        except (CallStateDown, ValidationError, KeyError, TypeError) as e:
            # the request went out: call-state commits the unlock before its own audit row, so even a 5xx may follow a lifted lock
            if not isinstance(e, CallStateDown) or (e.status or 0) >= 500 or str(e) in SENT_UNLOCK:
                log.warning(json.dumps({"event": "customer_unlock_outcome_unknown", "error_type": type(e).__name__}))
                await audit_off(ctx, who.user.id, "customer.unlock", res, "failure", "outcome unknown")
                raise ApiError(503, "outcome_unknown", "The unlock result is not known. Check the lock status before trying again.") from None
            await audit_off(ctx, who.user.id, "customer.unlock", res, "failure", "call_state_unavailable")
            raise unavailable(e) from None
        await audit_off(ctx, who.user.id, "customer.unlock", res, "success" if out.unlocked else "failure", "unlocked" if out.unlocked else "was_not_locked")
        return out

    resolve_limiter = RateLimit(time.time, limit=10)

    @r.post("/resolve", response_model=ResolveOut)
    async def resolve(body: ResolveIn, request: Request, who: Subject = Depends(require("audit.read"))):
        """An audit row's ref to the person behind it. The row names the ref only; the answer goes to this viewer and nowhere else."""
        ctx, res = request.app.state.ctx, f"customer:{body.ref}"
        if client is None:
            raise unavailable(NotConfigured("missing"))
        if not resolve_limiter.allow(who.sid):
            await audit_off(ctx, who.user.id, "customer.resolve", res, "denied", "rate_limit")
            raise ApiError(429, "rate_limited", "Too many lookups. Try again in a minute.", headers={"Retry-After": "60"})
        try:
            with _trace(request):
                raw = await client.customer_ref({"ref": body.ref})
            out = None if raw is None else ResolveOut.model_validate({k: raw.get(k) for k in ResolveOut.model_fields})
        except (CallStateDown, ValidationError, TypeError, AttributeError) as e:
            await audit_off(ctx, who.user.id, "customer.resolve", res, "failure", "call_state_unavailable")
            raise unavailable(e) from None
        if out is None or out.ref != body.ref:
            await audit_off(ctx, who.user.id, "customer.resolve", res, "failure", "not found")
            raise ApiError(404, "not_found", "No customer has this reference.")
        await audit_off(ctx, who.user.id, "customer.resolve", res, "success", "ok")
        return out

    return r
