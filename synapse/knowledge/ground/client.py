"""Async client for a grounding provider: POST /v1/ground and GET /v1/capabilities (contract v0.1, a draft).

One wall-clock budget covers connect, send and every read, so a slow-drip body cannot outlast the deadline. No exception
text holds the query, a label or a response body."""
import asyncio
import json
import logging
import ssl
import weakref
from datetime import date

import httpx

from synapse.knowledge.ground.mapping import Grounded, Unavailable, labels_for, parse
from synapse.tls.clients import _check, async_transport, sni_hook
from synapse.tracing import inject_headers

log = logging.getLogger("synapse.knowledge.ground")
MAX_BODY = 1 << 20   # a larger reply is an outage, not an answer
GRACE_S = 0.1   # a provider declines "deadline" at deadline_ms: let that reply arrive
DECLINE_LEAD_S = 0.5   # deadline_ms sits this far under the wait: the provider's own "deadline" decline arrives before our timeout fires
RETRY_AFTER_CAP_S = 30.0
OVERLOADED_CAP_S = 300.0   # contract v0.4 S11: a shed reply's Retry-After is trusted this far
ERROR_BODY = 1 << 14   # the part of a 503 or 429 reply read to find its code
NOT_AN_OUTAGE = frozenset({408, 429})   # any other 4xx is our own request refused
DEFAULT_PEER = "ground-provider"   # the stack identity (synapse/pki/spec.py) a provider must hold unless its entry names another: a server with the same host name is refused


class GroundClient:
    def __init__(self, url: str, token: str, transport: httpx.AsyncBaseTransport | None = None, server_name: str | None = None,
                 peer: str = DEFAULT_PEER, ground_path: str = "/v1/ground"):
        if server_name is not None and not (server_name := server_name.strip()):
            raise ValueError("server_name is set but blank")   # silently checking the URL host instead would fail every call
        self.url, self._token, self._transport, self.server_name, self.peer = url.rstrip("/"), token, transport, server_name, peer
        self.ground_path = ground_path
        if not _check(self.url) and server_name:   # the https-only rule is checked at start, not on the first call
            raise ValueError("a server name needs an https URL")
        self._clients: weakref.WeakKeyDictionary = weakref.WeakKeyDictionary()

    def _client(self) -> httpx.AsyncClient:
        """One client per running loop: an async client must not outlive the loop that opened its connections."""
        loop = asyncio.get_running_loop()
        if (client := self._clients.get(loop)) is None:
            self._clients[loop] = client = httpx.AsyncClient(base_url=self.url, transport=self._transport or async_transport(self.url, self.peer),
                                                             follow_redirects=False,
                                                             event_hooks={"request": [sni_hook(self.server_name)]} if self.server_name else None)
        return client

    async def aclose(self) -> None:
        for client in list(self._clients.values()):
            try:
                await client.aclose()
            except RuntimeError as e:   # a client of another, finished loop cannot be closed from this one
                log.debug("ground client not closed: %s", type(e).__name__)

    async def _send(self, method: str, path: str, budget_s: float, body: dict | None = None) -> bytes:
        # identity: a compressed body would be expanded before the size cap sees it
        headers = inject_headers({"Authorization": f"Bearer {self._token}", "Accept": "application/json", "Accept-Encoding": "identity"})
        try:
            client = self._client()
        except (ValueError, OSError):   # missing or unreadable client certificate files: ours to fix, not a bad body
            raise Unavailable("config_tls") from None
        try:
            async with asyncio.timeout(budget_s):
                async with client.stream(method, path, json=body, headers=headers, timeout=budget_s) as r:
                    if r.status_code != 200:
                        if 400 <= r.status_code < 500 and r.status_code not in NOT_AN_OUTAGE:
                            raise Unavailable(f"config_http_{r.status_code}")
                        if r.status_code == 503 and await _error_code(r) == "overloaded":   # shed before work started: not an outage, breaker-neutral (v0.4 S11)
                            raise Unavailable("overloaded", _retry_after(r, OVERLOADED_CAP_S))
                        if r.status_code == 429 and await _error_code(r) == "busy":   # at its max_concurrency: nothing was started, breaker-neutral like a shed
                            raise Unavailable("busy", _retry_after(r))
                        raise Unavailable(f"http_{r.status_code}", _retry_after(r) if r.status_code == 429 else 0.0)
                    if r.headers.get("Content-Encoding", "identity").lower() not in ("", "identity"):
                        raise Unavailable("encoding")
                    data = bytearray()
                    async for chunk in r.aiter_bytes():
                        data += chunk
                        if len(data) > MAX_BODY:
                            raise Unavailable("oversize")
                    return bytes(data)
        except (TimeoutError, httpx.TimeoutException):
            raise Unavailable("timeout") from None
        except httpx.HTTPError as e:
            # three codes, none with the cause's text: "tls" a handshake or certificate failure (ours to fix), "closed" the peer dropped the connection
            # before any response (TLS 1.3 reports a client certificate the provider refuses this way), "transport" the rest
            raise Unavailable("tls" if _is_tls(e) else "closed" if isinstance(e, (httpx.ReadError, httpx.RemoteProtocolError)) else "transport") from None

    async def ground(self, query: str, tier: str, agent: str, deadline_s: float, *, top_k: int, tags: list[str], as_of: date | None,
                     prefix: str, include_superseded: bool = False, max_evidence_chars: int | None = None, max_deadline_ms: int | None = None) -> Grounded:
        labels = labels_for(tier, agent)
        body = {"query": query, "labels": list(labels), "deadline_ms": max(1, int(max(deadline_s - DECLINE_LEAD_S, deadline_s / 2) * 1000)), "max_items": top_k}   # never under half the wait: a tiny budget is not sent as 1 ms
        if max_deadline_ms is not None:   # the provider's own advertised limit (capabilities limits.max_deadline_ms): more is refused or cut by it
            body["deadline_ms"] = min(body["deadline_ms"], max_deadline_ms)
        if tags:
            body["tags"] = tags
        if as_of:
            body["as_of"] = as_of.isoformat()
        if include_superseded:   # never null and never false: v0.4 reads a null in a known field as invalid
            body["include_superseded"] = True
        if max_evidence_chars is not None:   # only to a provider that declares supports.evidence_budget: a strict one may refuse an unknown field
            body["max_evidence_chars"] = max_evidence_chars
        raw = await self._send("POST", self.ground_path, deadline_s + GRACE_S, body)
        return parse(raw, frozenset(labels), top_k, allow_old=bool(as_of) or include_superseded, prefix=prefix,
                     budget=max_evidence_chars)

    async def capabilities(self, budget_s: float) -> dict:
        try:
            caps = json.loads(await self._send("GET", "/v1/capabilities", budget_s))
        except (ValueError, RecursionError):
            raise Unavailable("json") from None
        if not isinstance(caps, dict):
            raise Unavailable("schema")
        return caps


def _is_tls(e: BaseException) -> bool:
    """A handshake or certificate failure, from either end (a client certificate the provider refuses arrives as an alert on a later read)."""
    while e is not None:
        if isinstance(e, ssl.SSLError):
            return True
        e = e.__cause__ or e.__context__
    return False


def _retry_after(r: httpx.Response, cap: float = RETRY_AFTER_CAP_S) -> float:
    """Seconds from a Retry-After header, capped; an HTTP date or junk is no hint."""
    value = r.headers.get("Retry-After", "")
    return min(float(value), cap) if value.isascii() and value.isdigit() else 0.0


async def _error_code(r: httpx.Response) -> str | None:
    """The error code of a 503 or 429 reply's JSON body; any other body, or none, has none and is an ordinary outage or refusal. The body is never logged."""
    data = bytearray()
    async for chunk in r.aiter_bytes():
        data += chunk
        if len(data) > ERROR_BODY:
            return None
    try:
        body = json.loads(data)
    except (ValueError, RecursionError):
        return None
    return body.get("error") if isinstance(body, dict) else None
