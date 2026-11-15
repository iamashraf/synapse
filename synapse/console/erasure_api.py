"""POST /api/admin/erasure and GET /api/admin/erasure/summary: superuser only (admin.erasure.run).

The erase forwards to call-state's `POST /admin/customers/{id}/forget`. It is irreversible, so the body needs `confirm: true`.
The customer id is typed in, goes upstream and nowhere else: not echoed, not logged, not in the audit row (only a two-digit tail).
"""
import json
import logging
from typing import Literal

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from .auth import Subject, audit, require
from .calls_api import _trace
from .callstate_client import CallStateDown, NotConfigured, Refused
from .errors import ApiError

log = logging.getLogger("synapse.console")
ACTION = "admin.erasure.run"


class ErasureIn(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    customer_id: str = Field(pattern=r"^C[0-9]{4}$")
    confirm: Literal[True]


class ErasureOut(BaseModel):
    done: bool
    remaining: list[Literal["memory", "voiceprint"]]
    customer: str  # masked tail, e.g. "C**34"


class Summary(BaseModel):
    enrolled: int = Field(ge=0, le=10**9)
    opted_out: int = Field(ge=0, le=10**9)
    erased: int = Field(ge=0, le=10**9)


def build_router(calls) -> APIRouter:
    r = APIRouter(prefix="/api/admin/erasure")
    client = calls.client

    def unavailable(e: Exception) -> ApiError:
        log.warning(json.dumps({"event": "erasure_upstream_failed", "error_type": type(e).__name__}))
        if isinstance(e, NotConfigured):
            return ApiError(503, "not_configured", "Erasure is not configured on this server.")
        return ApiError(503, "dependency_down", "The erasure service is not available right now. Nothing was confirmed.")

    @r.post("", response_model=ErasureOut)
    async def erase(body: ErasureIn, request: Request, who: Subject = Depends(require(ACTION))):
        ctx, tail = request.app.state.ctx, "C**" + body.customer_id[-2:]
        res = f"customer:{tail}"
        if client is None:
            raise unavailable(NotConfigured("missing"))
        audit(ctx, who.user.id, "erasure.run", res, "attempt", "ok")
        try:
            with _trace(request):
                raw = await client.forget_customer(body.customer_id)
            out = ErasureOut.model_validate({"done": raw["done"], "remaining": raw.get("remaining", []), "customer": tail})
        except (CallStateDown, Refused, ValidationError, KeyError, TypeError) as e:
            audit(ctx, who.user.id, "erasure.run", res, "failure", "call state unavailable")
            raise unavailable(e) from None
        audit(ctx, who.user.id, "erasure.run", res, "success" if out.done else "failure",
              "forgotten" if out.done else f"partial: {out.remaining[0]}" if out.remaining else "refused")
        return out

    @r.get("/summary", response_model=Summary)
    async def summary(request: Request, who: Subject = Depends(require(ACTION))):
        if client is None:
            raise unavailable(NotConfigured("missing"))
        try:
            with _trace(request):
                return Summary.model_validate({k: v for k, v in (await client.voice_summary()).items() if k in Summary.model_fields})
        except (CallStateDown, ValidationError) as e:
            raise unavailable(e) from None

    return r
