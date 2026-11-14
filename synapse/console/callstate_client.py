"""The call-state staff routes (S1-S3, P1, P2) as a Protocol and an httpx client.

Later mTLS on 8803 with identity `console` is a config change: pass a base URL and an `httpx.AsyncClient`
built with the client certificate. Every request continues the current trace (`traceparent`). Any failure
(transport, status, bad JSON, wrong shape) is `CallStateDown` with a fixed message: upstream text never travels on.
"""
from typing import Protocol

import httpx

from synapse.tracing import inject_headers

TIMEOUT = httpx.Timeout(5.0, connect=2.0)


class CallStateDown(Exception):
    pass


class CallState(Protocol):
    async def list_calls(self, state: str = "live", limit: int = 50) -> list[dict]: ...
    async def get_call(self, id: str) -> dict | None: ...
    async def events(self, after: int | None = None, limit: int = 200) -> dict: ...
    async def reload_flows(self) -> dict: ...
    async def adopted(self) -> dict: ...


class HttpCallState:
    def __init__(self, base_url: str, client: httpx.AsyncClient | None = None):
        self.client = client or httpx.AsyncClient(base_url=base_url, timeout=TIMEOUT)

    async def _call(self, method: str, path: str, params: dict | None = None, ok_404: bool = False) -> dict | None:
        try:
            r = await self.client.request(method, path, params=params, headers=inject_headers({}))
            if ok_404 and r.status_code == 404:
                return None
            if r.status_code != 200:
                raise CallStateDown(f"status {r.status_code}")
            body = r.json()
        except CallStateDown:
            raise
        except (httpx.HTTPError, ValueError) as e:
            raise CallStateDown(type(e).__name__) from None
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
