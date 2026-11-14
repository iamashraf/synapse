"""GET /api/demo/simulator: the demo callers' ids for the caller page, from call-state, only in the demo posture.

No session: the caller page has none. Off (seed.posture() names a variable) the route is a plain 404. Only customer_id and
card_last4 and the demo label (name) go on to the browser, whatever else call-state sends (never a PIN or full card number).
"""
import re
import time

from fastapi import APIRouter, Request

from .calls_api import CallsConfig
from .callstate_client import CallStateDown
from .errors import ApiError
from .seed import posture
from .throttle import RateLimit

ID = re.compile(r"[A-Za-z0-9_-]{1,64}")
LAST4 = re.compile(r"[0-9]{4}")
MAX_ROWS = 50
NAME = re.compile(r"[A-Za-z][A-Za-z .'-]{0,63}")


def build_router(calls: CallsConfig) -> APIRouter:
    r = APIRouter(prefix="/api/demo")
    limiter = RateLimit(time.time)  # 30 a minute per source: generous for a page load

    @r.get("/simulator")
    async def simulator(request: Request):
        if posture() is not None or calls.client is None:
            raise ApiError(404, "not_found", "Nothing was found here.")
        if not limiter.allow("sim:" + (request.client.host if request.client else "")):
            raise ApiError(429, "rate_limited", "Too many requests. Try again in a minute.", headers={"Retry-After": "60"})
        try:
            items = (await calls.client.simulator()).get("callers")
        except CallStateDown:
            raise ApiError(503, "dependency_down", "The demo callers are not available right now.") from None
        if not isinstance(items, list):
            raise ApiError(503, "dependency_down", "The demo callers are not available right now.")
        out, seen = [], set()
        for c in items:
            if not isinstance(c, dict):
                continue
            n, i, l = c.get("name"), c.get("customer_id"), c.get("card_last4")
            if not all(isinstance(v, str) for v in (n, i, l)) or i in seen:
                continue
            if NAME.fullmatch(n) and ID.fullmatch(i) and LAST4.fullmatch(l):
                seen.add(i)
                out.append({"name": n, "customer_id": i, "card_last4": l})
        return {"callers": out[:MAX_ROWS]}

    return r
