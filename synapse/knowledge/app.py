"""Knowledge search service: tier from call state, refusal gate, numbered passages. Logs carry no query text."""
import logging
import os
import time
import urllib.parse
from pathlib import Path
from typing import Annotated, Literal, Protocol

import httpx
from fastapi import FastAPI, Header
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, StringConstraints

from synapse.knowledge import search
from synapse.knowledge.index import Index
from synapse.knowledge.passages import load_corpus

log = logging.getLogger("synapse.knowledge")
MAX_BODY = 4096
MAX_TOKEN = 256
VERIFIED_STATES = {"verified", "voice_verified", "strong_verified"}
DEFAULT_DOCS = Path(__file__).resolve().parents[2] / "knowledge" / "docs"


class CallStateClient(Protocol):
    def get_state(self, call_id: str, token: str) -> dict:
        """Return the call's state. Raise PermissionError on 401, 403 or 404, ConnectionError if call state is unreachable."""


class HttpCallState:
    # shortcut: its own retry and timeout; move into the shared service client base when one exists
    TIMEOUT = 2.0
    RETRY_AFTER = 0.2

    def __init__(self, url: str | None = None, transport: httpx.BaseTransport | None = None):
        self._url = (url or os.environ.get("CALLSTATE_URL", "http://127.0.0.1:8800")).rstrip("/")
        self._client = httpx.Client(transport=transport, timeout=self.TIMEOUT)

    def get_state(self, call_id: str, token: str) -> dict:
        url = f"{self._url}/calls/{urllib.parse.quote(call_id, safe='')}/state"
        for attempt in range(2):   # a GET is safe to retry once
            try:
                r = self._client.get(url, headers={"Authorization": f"Bearer {token}"})
            except httpx.TransportError:
                r = None
            if r is not None and r.status_code in (401, 403, 404):
                raise PermissionError
            if r is not None and r.status_code < 500:
                try:
                    body = r.json() if r.status_code == 200 else None
                except ValueError:
                    body = None
                if not isinstance(body, dict):
                    raise ConnectionError
                return body
            if attempt == 0:
                time.sleep(self.RETRY_AFTER)
        raise ConnectionError


class SearchBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    call_id: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_-]{1,64}$")]
    query: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=300)]
    tier: Literal["unverified", "verified"]


class BodyLimit:
    """ASGI middleware: 413 when Content-Length says too much (before reading) or the body read is too long."""

    def __init__(self, app, limit: int):
        self.app, self.limit = app, limit

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        length = dict(scope["headers"]).get(b"content-length")
        if length is not None and (not length.isdigit() or int(length) > self.limit):
            return await self._too_large(scope, receive, send)
        body, more = b"", True
        while more:
            message = await receive()
            if message["type"] != "http.request":
                return
            body += message.get("body", b"")
            more = message.get("more_body", False)
            if len(body) > self.limit:
                return await self._too_large(scope, receive, send)
        sent = False

        async def replay():
            nonlocal sent
            if not sent:
                sent = True
                return {"type": "http.request", "body": body, "more_body": False}
            return await receive()
        await self.app(scope, replay, send)

    @staticmethod
    async def _too_large(scope, receive, send):
        await JSONResponse({"detail": "request body too large"}, status_code=413)(scope, receive, send)


def _tier(body_tier: str, state: str) -> str:
    state_tier = "verified" if state in VERIFIED_STATES else "unverified"   # any unknown state is unverified
    return "verified" if body_tier == state_tier == "verified" else "unverified"


def _build_index() -> Index:
    docs = Path(os.environ.get("KNOWLEDGE_DOCS") or DEFAULT_DOCS)
    from synapse.knowledge.embed import BgeEmbedder, TokenCounter, model_dir   # a missing model file stops startup
    if search.needs_embedder():
        embedder = BgeEmbedder(model_dir())
        return Index.build(load_corpus(docs, embedder.count_tokens), embedder)
    return Index.build(load_corpus(docs, TokenCounter(model_dir()).count_tokens))


def create_app(index: Index | None = None, callstate: CallStateClient | None = None) -> FastAPI:
    if index is None:
        start = time.perf_counter()
        index = _build_index()
        log.info("index built passages=%d seconds=%.2f", len(index), time.perf_counter() - start)
    if not len(index):
        raise ValueError("index has no passages")
    callstate = callstate or HttpCallState()
    app = FastAPI()
    app.add_middleware(BodyLimit, limit=MAX_BODY)

    def done(call_id: str, status: str, started: float, score: float | None = None, ids: list[str] = ()) -> None:
        log.info("call_id=%s status=%s gate_score=%s passages=%s ms=%.1f", call_id, status,
                 "-" if score is None else f"{score:.4f}", ",".join(ids) or "-", (time.perf_counter() - started) * 1000)

    @app.get("/healthz")
    def healthz():
        return {"status": "ok", "passages": len(index)}

    @app.post("/search")
    def do_search(body: SearchBody, authorization: str = Header("")):
        started = time.perf_counter()
        token = authorization.removeprefix("Bearer ")
        try:
            if not token or len(token) > MAX_TOKEN:
                raise PermissionError
            state = callstate.get_state(body.call_id, token)
            if state.get("state") == "ended":
                raise PermissionError
        except PermissionError:
            done(body.call_id, "forbidden", started)
            return JSONResponse({"detail": "forbidden"}, status_code=403)
        except Exception:   # unreachable, slow or malformed: refuse, never assume a tier
            done(body.call_id, "callstate_unavailable", started)
            return JSONResponse({"detail": "call state unavailable"}, status_code=503)
        try:
            result = search.search(index, body.query, _tier(body.tier, str(state.get("state"))))
        except Exception:
            done(body.call_id, "search_error", started)
            return JSONResponse({"detail": "search unavailable"}, status_code=503)
        done(body.call_id, result.status, started, result.gate_score, [p.passage_id for p, _ in result.passages])
        return {"status": result.status, "gate_score": result.gate_score,
                "passages": [{"n": n, "passage_id": p.passage_id, "document": p.document, "heading_path": p.heading_path,
                              "score": float(s), "text": p.text} for n, (p, s) in enumerate(result.passages, 1)]}

    return app
