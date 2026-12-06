"""The proxy to a knowledge-service upstream shared by the answers and documents routes: anything but an expected
status is one fixed 503, and no upstream text travels on."""
import json
import logging
from dataclasses import dataclass

import httpx
from fastapi import Request
from pydantic import ValidationError

from synapse.tracing import inject_headers
from .calls_api import _trace
from .errors import ApiError

log = logging.getLogger("synapse.console")


@dataclass(frozen=True)
class Upstream:
    event: str  # the log event for every failure
    not_configured: str  # the 503 message when no client is set
    down: tuple[str, str]  # the ApiError code and message for an outage
    max_bytes: int
    unknown: str | None = None  # writes: a timeout, or a 200 that fails the checks, is outcome_unknown (it may have happened)

    async def call(self, client: httpx.AsyncClient | None, request: Request, method: str, path: str,
                   ok: tuple[int, ...] = (200, 404), **kw) -> httpx.Response:
        if client is None:
            raise ApiError(503, "not_configured", self.not_configured)
        write = self.unknown is not None and method != "GET"
        try:
            with _trace(request):
                resp = await client.request(method, path, headers=inject_headers({}), **kw)
        except httpx.HTTPError as e:
            log.warning(json.dumps({"event": self.event, "error_type": type(e).__name__}))
            if write and isinstance(e, httpx.TimeoutException):  # the service may have finished after we gave up
                raise ApiError(503, "outcome_unknown", self.unknown) from None
            raise ApiError(503, *self.down) from None
        if resp.status_code not in ok or len(resp.content) > self.max_bytes:
            log.warning(json.dumps({"event": self.event, "status": resp.status_code}))
            if write and resp.status_code == 200:  # the service said done: the write probably happened
                raise ApiError(503, "outcome_unknown", self.unknown)
            raise ApiError(503, *self.down)
        return resp

    def parse(self, model, resp: httpx.Response):
        try:
            return model.model_validate(resp.json()).model_dump()
        except (ValueError, ValidationError):
            log.warning(json.dumps({"event": self.event, "error_type": "shape"}))
            raise ApiError(503, *self.down) from None
