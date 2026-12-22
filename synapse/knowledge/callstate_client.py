"""The knowledge service's call-state client: the caller's tier and agent, read with the caller's own bearer."""
import asyncio
import json
import os
import time
import urllib.parse
import weakref
from typing import Protocol

import httpx

from synapse.tls.clients import async_transport, sync_transport


class CallStateClient(Protocol):
    def get_state(self, call_id: str, token: str, caller_sid: str = "") -> dict:
        """Return the call's state. Raise PermissionError on 401, 403 or 404, ConnectionError if call state is unreachable."""


class HttpCallState:
    TIMEOUT = 2.0          # per phase (connect, read, ...)
    TOTAL_TIMEOUT = 4.0    # whole call including the retry, so /search answers within about 5 s
    RETRY_AFTER = 0.2
    MAX_ANSWER = 16384

    def __init__(self, url: str | None = None, transport: httpx.BaseTransport | None = None,
                 total_timeout: float = TOTAL_TIMEOUT, atransport: httpx.AsyncBaseTransport | None = None):
        self._url = (url or os.environ.get("CALLSTATE_URL", "http://127.0.0.1:8800")).rstrip("/")
        self._client = httpx.Client(transport=transport or sync_transport(self._url), timeout=self.TIMEOUT)
        self._atransport = atransport or (transport if isinstance(transport, httpx.AsyncBaseTransport) else None)
        self._sync_only = transport is not None and self._atransport is None   # an injected sync transport has no async twin
        self._aclients: weakref.WeakKeyDictionary = weakref.WeakKeyDictionary()
        self._total = total_timeout

    def _attempt(self, url: str, headers: dict, deadline: float) -> tuple[int, bytes] | None:
        """(status, body), or None on a transport error, a slow answer or an oversized one."""
        try:
            timeout = httpx.Timeout(max(0.01, min(self.TIMEOUT, deadline - time.monotonic())))
            with self._client.stream("GET", url, headers=headers, timeout=timeout) as r:
                body = b""
                for chunk in r.iter_bytes():
                    body += chunk
                    if len(body) > self.MAX_ANSWER or time.monotonic() > deadline:
                        return None
                return r.status_code, body
        except httpx.TransportError:
            return None

    async def _aattempt(self, client: httpx.AsyncClient, url: str, headers: dict, deadline: float) -> tuple[int, bytes] | None:
        try:
            timeout = httpx.Timeout(max(0.01, min(self.TIMEOUT, deadline - time.monotonic())))
            async with client.stream("GET", url, headers=headers, timeout=timeout) as r:
                body = b""
                async for chunk in r.aiter_bytes():
                    body += chunk
                    if len(body) > self.MAX_ANSWER or time.monotonic() > deadline:
                        return None
                return r.status_code, body
        except httpx.TransportError:
            return None

    def _aclient(self) -> httpx.AsyncClient:
        """One client per running loop: an async client must not outlive the loop that opened its connections."""
        loop = asyncio.get_running_loop()
        if (client := self._aclients.get(loop)) is None:
            self._aclients[loop] = client = httpx.AsyncClient(transport=self._atransport or async_transport(self._url), timeout=self.TIMEOUT)
        return client

    @staticmethod
    def _decide(answer: tuple[int, bytes] | None) -> dict | None:
        """The state body, None for a retry; PermissionError or ConnectionError otherwise."""
        if answer is not None and answer[0] in (401, 403, 404):
            raise PermissionError
        if answer is not None and answer[0] < 500:
            try:
                body = json.loads(answer[1]) if answer[0] == 200 else None
            except ValueError:
                body = None
            if not isinstance(body, dict):
                raise ConnectionError
            return body
        return None

    def _call(self, call_id: str, token: str, caller_sid: str) -> tuple[str, dict]:
        return (f"{self._url}/calls/{urllib.parse.quote(call_id, safe='')}/state",
                {"Authorization": f"Bearer {token}", **({"X-Caller-Sid": caller_sid} if caller_sid else {})})

    def get_state(self, call_id: str, token: str, caller_sid: str = "") -> dict:
        url, headers = self._call(call_id, token, caller_sid)
        deadline = time.monotonic() + self._total
        for attempt in range(2):   # a GET is safe to retry once
            if (body := self._decide(self._attempt(url, headers, deadline))) is not None:
                return body
            if attempt == 0 and time.monotonic() + self.RETRY_AFTER < deadline:
                time.sleep(self.RETRY_AFTER)
            elif attempt == 0:
                break
        raise ConnectionError

    async def aget_state(self, call_id: str, token: str, caller_sid: str = "") -> dict:
        """get_state without holding a worker thread through the retry pause."""
        if self._sync_only:
            return await asyncio.to_thread(self.get_state, call_id, token, caller_sid)
        url, headers = self._call(call_id, token, caller_sid)
        client = self._aclient()
        deadline = time.monotonic() + self._total
        for attempt in range(2):
            if (body := self._decide(await self._aattempt(client, url, headers, deadline))) is not None:
                return body
            if attempt == 0 and time.monotonic() + self.RETRY_AFTER < deadline:
                await asyncio.sleep(self.RETRY_AFTER)
            elif attempt == 0:
                break
        raise ConnectionError
