"""The knowledge service client: one search per call, with the call id, the agent and the trace on the request."""
import asyncio
import os
from datetime import date

import httpx

from synapse.tracing import AGENT_HEADER
from synapse.workers.common import _trace_headers

TIMEOUT = 2.5  # seconds for one search request
RETRY_AFTER = 0.2  # seconds before the one retry
MAX_PASSAGES = 3
MAX_ANSWER_BYTES = 65536
PASSAGE_KEYS = ("passage_id", "document", "heading_path", "effective_date", "superseded_by", "text")
NOT_IN_CONTEXT = "not_in_context"


class KnowledgeUnavailable(Exception):
    pass


class KnowledgeClient:
    def __init__(self, call_id: str, worker_token: str, *, agent: str, base_url: str | None = None,
                 transport: httpx.AsyncBaseTransport | None = None):
        self.call_id = call_id
        self._http = httpx.AsyncClient(
            base_url=base_url or os.environ.get("KNOWLEDGE_URL", "http://127.0.0.1:8802"),
            headers={"Authorization": f"Bearer {worker_token}", AGENT_HEADER: agent},
            event_hooks={"request": [_trace_headers]}, transport=transport, timeout=TIMEOUT)

    async def aclose(self) -> None:
        await self._http.aclose()

    def set_agent(self, label: str) -> None:
        self._http.headers[AGENT_HEADER] = label

    async def search(self, query: str) -> dict:
        """The service's answer, checked. The tier asked for is always verified: the service lowers it to the caller's
        real tier from call state. One retry on a transport error only (a search is read-only)."""
        body = {"call_id": self.call_id, "query": query, "tier": "verified"}
        for attempt in range(2):
            try:
                r = await self._http.post("/search", json=body)
                break
            except httpx.TransportError:
                if attempt:
                    raise KnowledgeUnavailable("transport error") from None
                await asyncio.sleep(RETRY_AFTER)
        if r.status_code == 422:
            raise ValueError("the knowledge service refused the request")
        if r.status_code != 200 or len(r.content) > MAX_ANSWER_BYTES:
            raise KnowledgeUnavailable(f"status {r.status_code}")
        try:
            data = r.json()
            if data["status"] not in ("ok", NOT_IN_CONTEXT):
                raise KeyError("status")
            passages = data["passages"]
            if len(passages) > MAX_PASSAGES:
                raise ValueError("too many passages")
            for p in passages:
                if any(k not in p for k in PASSAGE_KEYS) or not all(isinstance(p[k], str) for k in ("passage_id", "document", "heading_path", "text")):
                    raise KeyError("passage")
                date.fromisoformat(p["effective_date"])
        except (ValueError, KeyError, TypeError, AttributeError):
            raise KnowledgeUnavailable("bad answer") from None
        return data
