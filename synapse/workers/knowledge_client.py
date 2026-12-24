"""The worker's client for the knowledge service: one search or answer record over HTTP, the answer checked for shape and size
before the worker uses it."""
import asyncio
import logging
import os
import re
from collections.abc import Callable
from datetime import date

import httpx

from synapse.knowledge.pastrange import PastRange
from synapse.knowledge.settings import MAX_TOP_K
from synapse.knowledge.timeout import knowledge_timeout_s
from synapse.tls.clients import async_transport
from synapse.tracing import AGENT_HEADER
from synapse.workers.common import _trace_headers

log = logging.getLogger(__name__)
TIMEOUT = knowledge_timeout_s()
RETRY_AFTER = 0.2
MAX_PASSAGES = MAX_TOP_K  # an agent's top_k may be set up to this on the Answer search page
MAX_ANSWER_BYTES = 65536
RECORD_TIMEOUT = 2.0
PASSAGE_KEYS = ("passage_id", "document", "heading_path", "effective_date", "superseded_by", "text")
NOT_IN_CONTEXT = "not_in_context"
PAST_DETAIL = "past edition could not be retrieved"   # the service's 503 for a past-period ask no provider could answer (knowledge/app.py)
NO_EDITION_DETAIL = "no edition in that period"   # the service's 404 for a period before the first edition on file: a plain answer, not an outage
NOTE_SHAPE = re.compile(r"The earliest edition on file is in force from \d{4}-\d{2}-\d{2}\.")   # the only note the service sends: built from a date, so it is safe to say


TRANSIENT_REASONS = frozenset({"deadline", "timeout", "no_time", "busy", "overloaded"})   # a later ask may work; any other cause (breaker open, no capabilities, an error) says nothing of the next one
REASON_SHAPE = re.compile(r"[a-z_]{1,30}")   # the service's fixed code: nothing else is read from a 503 body


class KnowledgeUnavailable(Exception):
    def __init__(self, message: str = "", reason: str = ""):
        super().__init__(message)
        self.reason = reason   # a fixed code, or empty when the cause is not known


class PastUnavailable(KnowledgeUnavailable):
    """The service could not read the past edition the caller asked about. Not "there is no such edition": the caller is told it could not be retrieved."""


class NoPastEdition(KnowledgeUnavailable):
    """No edition reaches back to the period the caller asked about: the service answered, so this is no outage. note: where the record starts, or empty."""
    def __init__(self, note: str = ""):
        super().__init__("no edition in that period")
        self.note = note


def _refusal(r: httpx.Response) -> dict:
    try:
        body = r.json() if len(r.content) <= MAX_ANSWER_BYTES else None
    except ValueError:
        return {}
    return body if isinstance(body, dict) else {}


class KnowledgeClient:
    def __init__(self, call_id: str, worker_token: str, *, agent: str, base_url: str | None = None,
                 transport: httpx.AsyncBaseTransport | None = None, caller_sid: Callable[[], str | None] = lambda: None):
        self.call_id = call_id
        self._sid = caller_sid

        async def sid_header(request: httpx.Request) -> None:
            if sid := self._sid():
                request.headers["X-Caller-Sid"] = sid
        base_url = base_url or os.environ.get("KNOWLEDGE_URL", "http://127.0.0.1:8802")
        self._http = httpx.AsyncClient(
            base_url=base_url,
            headers={"Authorization": f"Bearer {worker_token}", AGENT_HEADER: agent},
            event_hooks={"request": [_trace_headers, sid_header]}, transport=transport or async_transport(base_url), timeout=TIMEOUT)

    async def aclose(self) -> None:
        await self._http.aclose()

    def set_agent(self, label: str) -> None:
        self._http.headers[AGENT_HEADER] = label

    async def record(self, r: dict) -> None:
        """Post one answer record. Never raises: a record that cannot be stored is logged and the reply is unharmed.
        One retry on a transport error, which is safe because the service adds each answer_id once."""
        try:
            for attempt in range(2):
                try:
                    resp = await self._http.post("/answers", json=r, timeout=RECORD_TIMEOUT)
                    break
                except httpx.TransportError:
                    if attempt:
                        raise
            if resp.status_code != 200:
                log.warning("call %s: answer record not stored: status %d", self.call_id, resp.status_code)
        except Exception as e:
            log.warning("call %s: answer record not stored: %s", self.call_id, type(e).__name__)

    async def search(self, query: str, tag: str | None = None, tags: tuple[str, ...] = (), past: PastRange | None = None, budget_s: float | None = None,
                     speculative: bool = False) -> dict:
        """The service's answer, checked. The tier asked for is always verified: the service lowers it to the caller's
        real tier from call state. One retry on a connect error only: a timeout is not retried, it only delays the fixed line.
        `budget_s`: all this search may take, sent to the service as its budget and used as the request's timeout.
        `speculative`: begun before the turn needs it; the service refuses it as busy when the provider's slot is taken."""
        body = {"call_id": self.call_id, "query": query, "tier": "verified"}
        if tag:
            body["tag"] = tag
        if tags:
            body["tags"] = list(tags)
        if past is not None:   # read from the caller's own words, here: the service sees only the masked query, where a year is withheld
            body["past"] = {k: v.isoformat() for k, v in (("start", past.start), ("end", past.end)) if v}
        if speculative:   # sent only when true: a real search's body is as before
            body["speculative"] = True
        timeout = httpx.USE_CLIENT_DEFAULT
        if budget_s is not None:
            body["budget_ms"] = max(1, int(budget_s * 1000))
            timeout = min(TIMEOUT, budget_s)
        for attempt in range(2):
            try:
                r = await self._http.post("/search", json=body, timeout=timeout)  # the request hook adds X-Caller-Sid
                break
            except httpx.TransportError as e:
                if attempt or not isinstance(e, httpx.ConnectError):
                    raise KnowledgeUnavailable("transport error", "timeout" if isinstance(e, httpx.TimeoutException) else "") from None
                await asyncio.sleep(RETRY_AFTER)
        if r.status_code == 422:
            raise ValueError("the knowledge service refused the request")
        if r.status_code != 200 or len(r.content) > MAX_ANSWER_BYTES:
            refusal = _refusal(r)
            if r.status_code == 503 and refusal.get("detail") == PAST_DETAIL:
                raise PastUnavailable("status 503")
            if r.status_code == 404 and refusal.get("detail") == NO_EDITION_DETAIL:
                note = refusal.get("note")
                raise NoPastEdition(note if isinstance(note, str) and NOTE_SHAPE.fullmatch(note) else "")
            reason = refusal.get("reason")
            raise KnowledgeUnavailable(f"status {r.status_code}", reason if isinstance(reason, str) and REASON_SHAPE.fullmatch(reason) else "")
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
