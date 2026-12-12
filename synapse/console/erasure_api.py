"""POST /api/admin/erasure and GET /api/admin/erasure/summary: superuser only (erasure.run).

The erase forwards to call-state's `POST /admin/customers/{id}/forget`. It is irreversible, so the body needs `confirm: true`
and the subject reference typed a second time (`confirm_customer_id`), and a session may erase 3 times a minute.
The customer id goes upstream and nowhere else: not echoed (a two-digit tail), not logged; the audit row names its opaque ref.
"""
import json
import logging
import time
from typing import Literal

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field, StrictBool, ValidationError, model_validator

from .auth import Subject, audit_off, require
from .calls_api import _trace
from .callstate_client import CallStateDown, NotConfigured, Refused
from .customers_api import SENT_UNLOCK, customer_resource
from .errors import ApiError
from .throttle import RateLimit

log = logging.getLogger("synapse.console")
ACTION = "erasure.run"


class ErasureIn(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    customer_id: str = Field(pattern=r"^C[0-9]{4}$")
    confirm: StrictBool
    confirm_customer_id: str

    @model_validator(mode="after")
    def _confirmed(self):
        if self.confirm is not True or self.confirm_customer_id != self.customer_id:
            raise ValueError("not confirmed")  # one fixed message: the 422 never carries the input
        return self


class ErasureOut(BaseModel):
    done: bool
    remaining: list[Literal["memory", "voiceprint"]]
    customer: str


class Summary(BaseModel):
    enrolled: int = Field(ge=0, le=10**9)
    opted_out: int = Field(ge=0, le=10**9)
    erased: int = Field(ge=0, le=10**9)


def build_router(calls) -> APIRouter:
    r = APIRouter(prefix="/api/admin/erasure")
    client = calls.client
    limiter = RateLimit(time.time, limit=3)

    def unavailable(e: Exception) -> ApiError:
        log.warning(json.dumps({"event": "erasure_upstream_failed", "error_type": type(e).__name__}))
        if isinstance(e, NotConfigured):
            return ApiError(503, "not_configured", "Erasure is not configured on this server.")
        return ApiError(503, "dependency_down", "The erasure service is not available right now. Nothing was confirmed.")

    @r.post("", response_model=ErasureOut)
    async def erase(body: ErasureIn, request: Request, who: Subject = Depends(require(ACTION))):
        ctx, tail = request.app.state.ctx, "C**" + body.customer_id[-2:]
        res = "customer:unresolved"
        if client is None:
            raise unavailable(NotConfigured("missing"))
        if not limiter.allow(who.sid):
            await audit_off(ctx, who.user.staff_id, "erasure.run", res, "denied", "rate_limit")
            raise ApiError(429, "rate_limited", "Too many erasures. Try again in a minute.", headers={"Retry-After": "60"})
        try:
            with _trace(request):
                res = await customer_resource(client, body.customer_id)  # the ref before the erase: the rows name what was erased
        except CallStateDown as e:
            await audit_off(ctx, who.user.staff_id, "erasure.run", res, "failure", "call_state_unavailable")
            raise unavailable(e) from None
        await audit_off(ctx, who.user.staff_id, "erasure.run", res, "attempt", "ok")
        try:
            with _trace(request):
                raw = await client.forget_customer(body.customer_id)
            out = ErasureOut.model_validate({"done": raw["done"], "remaining": raw.get("remaining", []), "customer": tail})
        except (CallStateDown, Refused, ValidationError, KeyError, TypeError) as e:
            # the request went out: call-state erases before it answers, so a 5xx, a timeout or a bad answer may follow an erase that happened
            if not isinstance(e, Refused) and (not isinstance(e, CallStateDown) or (e.status or 0) >= 500 or str(e) in SENT_UNLOCK):
                log.warning(json.dumps({"event": "erasure_outcome_unknown", "error_type": type(e).__name__}))
                await audit_off(ctx, who.user.staff_id, "erasure.run", res, "failure", "outcome unknown")
                raise ApiError(503, "outcome_unknown", "The erasure result is not known. Check the summary before trying again.") from None
            await audit_off(ctx, who.user.staff_id, "erasure.run", res, "failure", "call_state_unavailable")
            raise unavailable(e) from None
        await audit_off(ctx, who.user.staff_id, "erasure.run", res, "success" if out.done else "failure",
              "forgotten" if out.done else f"partial_{out.remaining[0]}" if out.remaining else "refused")
        return out

    @r.get("/summary", response_model=Summary)
    async def summary(request: Request, who: Subject = Depends(require(ACTION))):
        if client is None:
            raise unavailable(NotConfigured("missing"))
        try:
            with _trace(request):
                return Summary.model_validate({k: v for k, v in (await client.voice_summary()).items() if k in Summary.model_fields})
        except (CallStateDown, ValidationError, AttributeError) as e:  # AttributeError: an answer that is not a dict
            raise unavailable(e) from None

    return r
