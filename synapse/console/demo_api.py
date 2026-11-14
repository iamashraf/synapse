"""GET /api/demo/simulator: the demo callers' ids for the caller page, from call-state, only in the demo posture.

No session: the caller page has none. Off (SYNAPSE_DEMO_SEED is not 1) the route is a plain 404. Only customer_id and
card_last4 and the demo label (name) go on to the browser, whatever else call-state sends (never a PIN or full card number).
"""
import os
import re

from fastapi import APIRouter

from .calls_api import CallsConfig
from .callstate_client import CallStateDown
from .errors import ApiError

ID = re.compile(r"[A-Za-z0-9_-]{1,64}")
LAST4 = re.compile(r"[0-9]{4}")
NAME = re.compile(r"[A-Za-z][A-Za-z .'-]{0,63}")


def build_router(calls: CallsConfig) -> APIRouter:
    r = APIRouter(prefix="/api/demo")

    @r.get("/simulator")
    async def simulator():
        if os.environ.get("SYNAPSE_DEMO_SEED") != "1" or calls.client is None:
            raise ApiError(404, "not_found", "Nothing was found here.")
        try:
            items = (await calls.client.simulator()).get("callers")
        except CallStateDown:
            raise ApiError(503, "dependency_down", "The demo callers are not available right now.") from None
        if not isinstance(items, list):
            raise ApiError(503, "dependency_down", "The demo callers are not available right now.")
        return {"callers": [{"name": c["name"], "customer_id": c["customer_id"], "card_last4": c["card_last4"]} for c in items
                            if isinstance(c, dict) and NAME.fullmatch(str(c.get("name", ""))) and ID.fullmatch(str(c.get("customer_id", "")))
                            and LAST4.fullmatch(str(c.get("card_last4", "")))]}

    return r
