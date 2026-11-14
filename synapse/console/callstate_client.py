"""The call-state staff routes (S1-S3, P1, P2) as a Protocol and an httpx client.

Later mTLS on 8803 with identity `console` is a config change: pass a base URL and an `httpx.AsyncClient`
built with the client certificate. Every request continues the current trace (`traceparent`). Any failure
(transport, status, bad JSON, wrong shape) is `CallStateDown` with a fixed message: upstream text never travels on.
"""
import json
import logging
from typing import Protocol

import httpx

from synapse.providers.secrets import SecretFileError, read_secret_file
from synapse.tracing import inject_headers

log = logging.getLogger("synapse.console")
TIMEOUT = httpx.Timeout(5.0, connect=2.0)
STAFF_SECRET_HEADER = "X-Staff-Token"  # the one place the header name lives
MIN_SECRET = 32


class CallStateDown(Exception):
    pass


class NotConfigured(CallStateDown):
    """No usable staff secret (`missing`) or call-state refused it (`rejected`). Never a user-facing 401."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


class CallState(Protocol):
    async def list_calls(self, state: str = "live", limit: int = 50) -> list[dict]: ...
    async def get_call(self, id: str) -> dict | None: ...
    async def events(self, after: int | None = None, limit: int = 200) -> dict: ...
    async def reload_flows(self) -> dict: ...
    async def adopted(self) -> dict: ...


class HttpCallState:
    def __init__(self, base_url: str, client: httpx.AsyncClient | None = None, *, staff_token_file: str | None = None,
                 staff_token: str | None = None):
        """The secret comes from `staff_token_file` (read once here and again after a refusal) or, in tests, `staff_token`.
        Requests are relative to the client's base URL, so the secret only ever goes to the configured origin."""
        self.client = client or httpx.AsyncClient(base_url=base_url, timeout=TIMEOUT)
        self._file, self._token = staff_token_file, (staff_token if staff_token and len(staff_token) >= MIN_SECRET else None)
        if staff_token is None:
            self._reload()
        log.info(json.dumps({"event": "staff_token", "configured": self.configured}))

    @property
    def configured(self) -> bool:
        return self._token is not None

    def _reload(self) -> None:
        self._token = None
        if not self._file:
            return
        try:
            value = read_secret_file(self._file, entry="staff_token").reveal()
        except SecretFileError:
            return
        self._token = value if len(value) >= MIN_SECRET else None

    async def _call(self, method: str, path: str, params: dict | None = None, ok_404: bool = False) -> dict | None:
        for attempt in (0, 1):
            token = self._token
            if token is None:
                raise NotConfigured("missing")
            try:
                r = await self.client.request(method, path, params=params,
                                              headers={**inject_headers({}), STAFF_SECRET_HEADER: token})
            except httpx.HTTPError as e:
                raise CallStateDown(type(e).__name__) from None
            if r.status_code in (401, 403):
                if attempt == 0 and self._file:
                    self._reload()  # rotation: one re-read, one retry when it changed
                    if self._token != token:
                        continue
                raise NotConfigured("rejected")
            break
        if ok_404 and r.status_code == 404:
            return None
        if r.status_code != 200:
            raise CallStateDown(f"status {r.status_code}")
        try:
            body = r.json()
        except ValueError:
            raise CallStateDown("json") from None
        if not isinstance(body, dict):
            raise CallStateDown("shape")
        return body

    async def list_calls(self, state: str = "live", limit: int = 50) -> list[dict]:
        items = (await self._call("GET", "/staff/calls", {"state": state, "limit": limit})).get("items")
        if not isinstance(items, list):
            raise CallStateDown("shape")
        return items

    async def get_call(self, id: str) -> dict | None:
        return await self._call("GET", f"/staff/calls/{id}", ok_404=True)

    async def events(self, after: int | None = None, limit: int = 200) -> dict:
        params = {"limit": limit} if after is None else {"after": after, "limit": limit}
        return await self._call("GET", "/staff/events", params)

    async def reload_flows(self) -> dict:
        return await self._call("POST", "/staff/flows/reload")

    async def adopted(self) -> dict:
        return await self._call("GET", "/staff/flows/adopted")

    async def aclose(self) -> None:
        await self.client.aclose()
