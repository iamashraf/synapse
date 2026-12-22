"""Knowledge search service: tier from call state, refusal gate, numbered passages. Logs carry no query text.

Also keeps the answer records the workers post (POST /answers)."""
import asyncio
import contextlib
import hmac
import json
import logging
import os
import re
import threading
import time
import urllib.parse
import weakref
from collections.abc import Callable
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Annotated, Literal, Protocol

import httpx
from fastapi import FastAPI, Header, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool
from opentelemetry import trace
from opentelemetry.propagate import extract
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from synapse.ids import HEX32 as ANSWER_ID
from synapse.bodylimit import BodyLimit
from synapse.guard import mask_display
from synapse.knowledge import search
from synapse.knowledge import result as gate
from synapse.knowledge.docstore import MAX_UPLOAD, DocRefused, DocStore
from synapse.knowledge.answerlog import MISS_REASONS, AnswerLog, AnswerRecord, db_path
from synapse.knowledge.backend import KnowledgeBackend, load_backend
from synapse.knowledge.cache import AnswerCache, storable
from synapse.knowledge.ground import router as ground_router
from synapse.knowledge.ground.mapping import Unavailable
from synapse.knowledge.index import Index
from synapse.knowledge.passages import DOMAIN_TAGS, SCOPE, SHARED, load_corpus
from synapse.knowledge.settings import RetrievalSettings, embedding_dir, load_settings
from synapse.providers.secrets import SecretFileError, read_secret_file
from synapse.knowledge.trim import PASSAGE_TOKEN_CAP, trim_passage
from synapse.knowledge.vectorcache import VectorCache
from synapse.tls.clients import async_transport, sync_transport
from synapse.tracing import join_call, make_provider, trace_requests

log = logging.getLogger("synapse.knowledge")
MAX_BODY = 4096
MAX_ANSWER_BODY = 32768
MAX_REVIEW_BODY = 8192   # a 500-character note sent JSON-escaped is up to 12 bytes a character
MAX_DOC_BODY = MAX_UPLOAD * 4 // 3 + 4096   # a base64 upload and its JSON frame
RETRY_AFTER_S = 5.0   # the rebuild retry after an edition's double fault runs on its own this long after, not only on a console read
PURGE_EVERY = 24 * 3600.0   # seconds between purges of answer records older than 90 days
# idle pages (model weights, vectors) are swapped out by an overcommitted host, so a call's first search took 8-10 s
KEEP_WARM_S = 30.0
WARM_QUERY = "opening hours"
MAX_TOKEN = 256
MIN_READ_TOKEN = 32
LIST_CAP = 100   # the most rows one GET /answers returns
CALL_ID = r"^[A-Za-z0-9_-]{1,64}$"
REVIEW_PATH = re.compile(r"/answers/[^/]+/review")
VERIFIED_STATES = {"verified", "voice_verified", "strong_verified"}
DEFAULT_DOCS = Path(__file__).resolve().parents[2] / "seed" / "sample-bank" / "knowledge" / "docs"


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


class SearchBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    call_id: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_-]{1,64}$")]
    query: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=300)]
    tier: Literal["unverified", "verified"]
    tag: Literal[tuple(sorted(DOMAIN_TAGS))] | None = None   # a topic tag for a near-miss question; an unknown one is a 422
    tags: list[Literal[tuple(sorted(DOMAIN_TAGS))]] | None = Field(None, min_length=1, max_length=len(DOMAIN_TAGS))   # a set: a passage with any one of them matches
    cache_key: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{32}$")] | None = None   # the agent version: ask for a cached answer


class UploadBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    filename: Annotated[str, StringConstraints(max_length=120)]
    content_b64: str   # the body cap bounds it; docstore checks the decoded size
    audience: Literal["public", "verified"]
    tags: list[Literal[tuple(sorted(DOMAIN_TAGS))]] = Field([], max_length=len(DOMAIN_TAGS))   # a set from the closed list


class ApproveBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    approved_by: Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_.-]{1,40}$")]
    supersedes: Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9-]{0,40}$")] | None = None   # an approved upload this draft replaces


class WithdrawBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    withdrawn_by: Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_.-]{1,40}$")]


class ReviewBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    verdict: Literal["correct", "incorrect"]
    reviewer: Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_.-]{1,40}$")]
    note: str = Field("", max_length=500)   # stored masked for the tuning export; never returned


class RouteBodyLimit:
    """ASGI middleware: the body cap is larger for /answers, /documents and the answer review than for the rest."""

    def __init__(self, app):
        self.search, self.answers, self.docs = BodyLimit(app, MAX_BODY), BodyLimit(app, MAX_ANSWER_BODY), BodyLimit(app, MAX_DOC_BODY)
        self.review = BodyLimit(app, MAX_REVIEW_BODY)

    async def __call__(self, scope, receive, send):
        path = scope["path"] if scope["type"] == "http" else ""
        await (self.docs if path == "/documents" else self.answers if path == "/answers" else self.review if REVIEW_PATH.fullmatch(path)
               else self.search)(scope, receive, send)


class BearerShape:
    """ASGI middleware: 403 before the body is read or validated unless there is a "Bearer <token>" header of sane length.

    The token itself can only be checked with the call ID from the body, so call state checks it after validation.
    """

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and scope["method"] == "POST" and scope["path"] in ("/search", "/answers"):   # the console's reads carry no bearer
            header = dict(scope["headers"]).get(b"authorization", b"")
            token = header[len(b"Bearer "):] if header.startswith(b"Bearer ") else b""
            if not token.strip() or len(token) > MAX_TOKEN:
                return await JSONResponse({"detail": "forbidden"}, status_code=403)(scope, receive, send)
        await self.app(scope, receive, send)


def _bearer_ok(scope, token: bytes) -> bool:
    header = dict(scope["headers"]).get(b"authorization", b"")
    given = header[len(b"Bearer "):] if header.startswith(b"Bearer ") else b""
    return len(given) <= MAX_TOKEN and hmac.compare_digest(given, token)


class ReadGate:
    """ASGI middleware for the answer-log reads (GET /answers, GET /answers/{id}): a shared-secret bearer on top of the peer identity.

    No token configured (or a short one): every read is 503, never open. A missing or wrong bearer is one 403 whatever was wrong.
    The check runs before the route, so a bad query string cannot tell an unauthenticated caller anything."""

    def __init__(self, app, token: str | None):
        self.app, self.token = app, token.encode() if token else None

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and scope["method"] == "GET" and (scope["path"] == "/answers" or scope["path"].startswith("/answers/")):
            if self.token is None:
                return await JSONResponse({"detail": "not configured"}, status_code=503)(scope, receive, send)
            if not _bearer_ok(scope, self.token):
                return await JSONResponse({"detail": "forbidden"}, status_code=403)(scope, receive, send)
        await self.app(scope, receive, send)


class WriteGate(ReadGate):
    """The same check for every /documents route, any method, and POST /answers/{id}/review, with its own token
    (KNOWLEDGE_WRITE_TOKEN_FILE): the read token does not open them."""

    def __init__(self, app, token: str | None):
        super().__init__(app, token if token and len(token) >= MIN_READ_TOKEN else None)   # a short token is no token

    async def __call__(self, scope, receive, send):
        path = scope["path"] if scope["type"] == "http" else ""
        if path == "/documents" or path.startswith("/documents/") or (scope.get("method") == "POST" and REVIEW_PATH.fullmatch(path)):
            if self.token is None:
                return await JSONResponse({"detail": "not configured"}, status_code=503)(scope, receive, send)
            if not _bearer_ok(scope, self.token):
                return await JSONResponse({"detail": "forbidden"}, status_code=403)(scope, receive, send)
        await self.app(scope, receive, send)


def write_token_from_env(env=os.environ) -> str | None:
    """KNOWLEDGE_WRITE_TOKEN_FILE: as the read token, a separate file. Unset, unreadable or short: None (every /documents route and the answer review are 503)."""
    path = env.get("KNOWLEDGE_WRITE_TOKEN_FILE")
    if not path:
        return None
    try:
        value = read_secret_file(path, entry="knowledge-write-token").reveal()
    except SecretFileError:
        log.warning("write token unusable: the documents routes and the answer review stay closed")
        return None
    return value if len(value) >= MIN_READ_TOKEN else None


def read_token_from_env(env=os.environ) -> str | None:
    """KNOWLEDGE_READ_TOKEN_FILE names a mode-600 file of at least MIN_READ_TOKEN characters. Unset, unreadable or short: None (reads answer 503)."""
    path = env.get("KNOWLEDGE_READ_TOKEN_FILE")
    if not path:
        return None
    try:
        value = read_secret_file(path, entry="knowledge-read-token").reveal()
    except SecretFileError:
        log.warning("answers read token unusable: the answers reads stay closed")
        return None
    return value if len(value) >= MIN_READ_TOKEN else None


def _tier(body_tier: str, state: str) -> str:
    state_tier = "verified" if state in VERIFIED_STATES else "unverified"   # any unknown state is unverified
    return "verified" if body_tier == state_tier == "verified" else "unverified"


def response_body(result: gate.SearchResult, query: str, count_tokens: Callable[[str], int], cap: int = PASSAGE_TOKEN_CAP,
                  settings: RetrievalSettings = RetrievalSettings()) -> dict:
    """The /search answer: each passage trimmed to `cap` tokens around the query."""
    passages = []
    for n, (p, s) in enumerate(result.passages, 1):
        text = trim_passage(p.text, query, cap, count_tokens)
        passages.append({"n": n, "passage_id": p.passage_id, "document": p.document, "heading_path": p.heading_path, "audience": p.audience,
                         "effective_date": p.effective_date, "superseded_by": p.superseded_by, "tags": list(p.tags), "score": float(s),
                         "text": text, "tokens": count_tokens(text)})
    return {"status": result.status, "gate_score": result.gate_score, "passages": passages,
            "settings": settings.model_kwargs(),
            "low_confidence": result.status == "ok" and result.gate_score < max(gate.effective_threshold(), settings.min_score or 0.0) + gate.LOW_CONFIDENCE_MARGIN}


def answer_view(a: dict, full: bool) -> dict:
    """What the console may read of an answer record: masked again on the way out, no token counts, no reviewer name or note."""
    out = {"answer_id": a["answer_id"], "call_id": a["call_id"], "created_at": a["created_at"], "agent": a["agent"],
           "question": mask_display(a["question"]), "status": a["status"], "gate_score": a.get("gate_score"), "cited": a["cited"],
           "tags": a.get("tags", []), "cache": a.get("cache"), "review": None if a["review"] is None else {k: a["review"][k] for k in ("verdict", "reviewed_at")}}
    if full:
        out |= {"trace_id": a.get("trace_id"), "spoken": mask_display(a["spoken"]), "failures": [mask_display(f) for f in a["failures"]],
                "checks": a["checks"], "passages": [{k: p.get(k) for k in ("passage_id", "n", "document", "tags")} for p in a["passages"]]}
    return out


def _dirs() -> tuple[Path, Path, Path, Path]:
    """(the bank's own documents, drafts, approved uploads, withdrawn ones); the last three sit in the data volume beside the answer log."""
    data = db_path().parent
    return (Path(os.environ.get("KNOWLEDGE_DOCS") or DEFAULT_DOCS), Path(os.environ.get("KNOWLEDGE_DRAFTS") or data / "drafts"),
            Path(os.environ.get("KNOWLEDGE_APPROVED") or data / "approved"), Path(os.environ.get("KNOWLEDGE_WITHDRAWN") or data / "withdrawn"))


def _build_index() -> tuple[Index, Callable[[str], int], Callable[[], Index], Callable[[tuple], Index] | None]:
    """The last item builds an index for another chunking or embedding (an agent's settings); None for a plugged-in backend."""
    if (spec := os.environ.get("KNOWLEDGE_BACKEND")):
        return (*load_backend(spec), None)
    docs, _, approved, _ = _dirs()   # never drafts, never withdrawn

    kept: dict[tuple, tuple] = {}   # profile -> (embedder or counter, memory-only cache): kept across rebuilds, so a change embeds only new passages
    kept_lock = threading.Lock()

    def for_profile(profile: tuple[int, int, str]) -> Index:   # memory-only vector cache: the default one is pruned to the default index
        tokens, overlap, name = profile
        with kept_lock:
            if (hit := kept.get(profile)) is None:
                kept[profile] = hit = (embed.BgeEmbedder(embedding_dir(name)) if search.needs_embedder()
                                       else embed.TokenCounter(embedding_dir(name)), VectorCache())
        tool, cache = hit
        if not search.needs_embedder():
            return Index.build(load_corpus(docs, tool.count_tokens, tokens, overlap, extra=approved))
        return Index.build(load_corpus(docs, tool.count_tokens, tokens, overlap, extra=approved), tool, cache=cache)
    from synapse.memory import embed   # a missing model file stops startup
    if search.needs_embedder():
        embedder = embed.BgeEmbedder(embed.model_dir())
        # a document change embeds only its own passages; the file sits beside the answer log, in the data volume
        cache = VectorCache(db_path().parent / "passage-vectors.npz",
                            embed.model_id(embed.model_dir()), embedder.dim)
        rebuild = lambda: Index.build(load_corpus(docs, embedder.count_tokens, extra=approved), embedder, cache=cache)
        return rebuild(), embedder.count_tokens, rebuild, for_profile
    counter = embed.TokenCounter(embed.model_dir())
    rebuild = lambda: Index.build(load_corpus(docs, counter.count_tokens, extra=approved))
    return rebuild(), counter.count_tokens, rebuild, for_profile


def _word_count(text: str) -> int:
    return len(text.split())


def _file_sig(path: str | None) -> tuple[int, int] | None:
    try:
        st = os.stat(path) if path else None
    except OSError:
        return None
    return (st.st_mtime_ns, st.st_size) if st else None


def create_app(index: KnowledgeBackend | None = None, callstate: CallStateClient | None = None,
               count_tokens: Callable[[str], int] | None = None, answer_log: AnswerLog | None = None,
               settings: dict[str, RetrievalSettings] | None = None, read_token: str | None = None, write_token: str | None = None,
               docstore: DocStore | None = None, rebuild: Callable[[], Index] | None = None,
               for_profile: Callable[[tuple], KnowledgeBackend] | None = None, tracer_provider=None,
               keep_warm: float | None = None) -> FastAPI:
    """`count_tokens` is the counter the index was built with; an index passed in without one is counted in words.
    `keep_warm`: seconds between background searches that keep the live index's pages resident (app.state.stop_warm ends them)."""
    docstore = docstore or DocStore(*_dirs())
    docstore.recover()   # before the startup index: an edition a crash left half done is finished, so its old document never loads
    if index is None:
        start = time.perf_counter()
        index, count_tokens, rebuild, for_profile = _build_index()
        log.info("index built passages=%d seconds=%.2f", len(index), time.perf_counter() - start)
    if not len(index):
        raise ValueError("index has no passages")
    count_tokens = count_tokens or _word_count
    callstate = callstate or HttpCallState()
    settings_path = os.environ.get("KNOWLEDGE_SETTINGS") if settings is None else None   # passed-in settings are fixed
    settings_sig = _file_sig(settings_path)
    settings = load_settings() if settings is None else settings
    settings_lock = threading.Lock()

    def current_settings() -> dict[str, RetrievalSettings]:
        """One stat per call; the file is re-read only when its mtime or size changed. A bad or missing file keeps the old value."""
        nonlocal settings, settings_sig
        sig = _file_sig(settings_path)
        if settings_path and sig is not None and sig != settings_sig:
            with settings_lock:
                if sig != settings_sig:
                    try:
                        settings = load_settings(settings_path)   # one reference swap, so a search never sees half a file
                    except Exception:
                        log.warning("settings reload refused code=settings_reload_invalid")   # fixed text: no file content
                    settings_sig = sig   # a bad file is not retried until it changes again
        return settings
    by_profile: dict[tuple, tuple[KnowledgeBackend, KnowledgeBackend]] = {}   # profile -> (the live index it was built beside, its index)
    profile_locks: dict[tuple, threading.Lock] = {}   # one lock per profile: a slow rebuild holds up only that profile's searches
    profile_guard = threading.Lock()

    def index_for(cfg: RetrievalSettings) -> KnowledgeBackend:
        """The index for an agent's chunking and embedding. The default one is the live index. Another is built on its first
        search and again after any document change (the live index was replaced); one no agent uses any more is dropped."""
        live = index
        if for_profile is None or cfg.index_profile == RetrievalSettings().index_profile:
            return live
        with profile_guard:
            for p in by_profile.keys() - {c.index_profile for c in current_settings().values()}:
                by_profile.pop(p, None)
            lock = profile_locks.setdefault(cfg.index_profile, threading.Lock())
        with lock:
            if (hit := by_profile.get(cfg.index_profile)) is None or hit[0] is not live:
                by_profile[cfg.index_profile] = hit = (live, for_profile(cfg.index_profile))
            return hit[1]

    def cache_on(cfg: RetrievalSettings) -> bool:   # passage ids mean other text under another chunking: the cache is for the default only
        return cfg.answer_cache and cfg.index_profile == RetrievalSettings().index_profile

    answer_log = answer_log or AnswerLog(db_path())
    answer_log.purge()
    last_purge = time.monotonic()
    cache = AnswerCache()

    def cache_key(scope: str, version_key: str, tags, content: str) -> tuple:
        return scope, version_key, tuple(sorted(tags or ())), content

    def remember(body: AnswerRecord, state: str) -> None:
        """Store a clean public answer. Every condition is checked here too: the worker's mark alone is not enough."""
        live = index
        if not (body.cache_key and body.cache == "miss" and body.status == "cited" and not body.failures and not body.low_confidence
                and body.cited and state == "unverified" and cache_on(current_settings().get(body.agent, RetrievalSettings()))):
            return
        public = {p.passage_id: p for p in live.passages if p.audience == "public"}
        shown = {str(p.get("passage_id")) for p in body.passages} | set(body.cited)
        if not shown <= public.keys() or not storable(body.question, body.spoken, [public[i] for i in body.cited]):
            return
        cache.put(cache_key(body.agent, body.cache_key, body.searched_tags, live.version), live.embed_query(body.question),
                  body.spoken, body.cited, body.answer_id, body.question)

    @contextlib.asynccontextmanager
    async def lifespan(_app):
        yield
        if ground is not None:   # assigned below, before the first request
            await ground.aclose()

    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    app.state.stop_warm = stop_warm = threading.Event()

    def warm() -> None:
        while not stop_warm.wait(keep_warm):
            try:
                index.search(WARM_QUERY, "unverified")   # the live index at each tick, so a rebuilt one is warmed too
            except Exception as e:
                log.warning("keep-warm search failed: %s", type(e).__name__)

    if keep_warm:
        threading.Thread(target=warm, name="knowledge-keep-warm", daemon=True).start()
    app.add_middleware(RouteBodyLimit)
    app.add_middleware(ReadGate, token=read_token_from_env() if read_token is None else read_token)
    app.add_middleware(WriteGate, token=write_token_from_env() if write_token is None else write_token)
    app.add_middleware(BearerShape)   # added last, so it runs first
    if provider := tracer_provider or make_provider("knowledge"):
        trace_requests(app, "knowledge", provider, paths=("/search",))   # only a search whose call call-state vouched for exports (join_call)

    @app.exception_handler(RequestValidationError)
    def invalid(request, exc):   # fixed text: a 422 never echoes the caller's input
        return JSONResponse({"detail": "invalid request"}, status_code=422)

    def done(call_id: str, status: str, started: float, score: float | None = None, ids: list[str] = (), tag: str | None = None,
             scope: str = "-", top_k: int = 0, by: str = "", failed: str = "") -> None:
        """by, failed: only with the provider layer on: who answered, and the code the provider failed with (a hidden outage still shows)."""
        log.info("call_id=%s status=%s gate_score=%s tag=%s passages=%s scope=%s top_k=%d%s ms=%.1f", call_id, status,
                 "-" if score is None else f"{score:.4f}", tag or "-", ",".join(ids) or "-", scope, top_k,
                 f" served={by} provider_error={failed or '-'}" if by else "", (time.perf_counter() - started) * 1000)
        span = trace.get_current_span()   # ids and scores only, never the query
        span.set_attribute("synapse.knowledge.gate_score", -1.0 if score is None else float(score))
        span.set_attribute("synapse.knowledge.tag", tag or "")
        span.set_attribute("synapse.knowledge.passages", ",".join(ids))
        if by:
            span.set_attribute("synapse.knowledge.served", by)
            span.set_attribute("synapse.knowledge.provider_error", failed or "-")

    @app.get("/healthz")
    async def healthz():
        return {"status": "ok", "passages": len(index)}

    @app.post("/search")
    async def do_search(body: SearchBody, authorization: str = Header(""), x_caller_sid: str = Header(""),
                        x_synapse_agent: str = Header("")):
        started = time.perf_counter()
        token = authorization.removeprefix("Bearer ")
        try:
            if not token or len(token) > MAX_TOKEN:
                raise PermissionError
            aget = getattr(callstate, "aget_state", None)   # a slow call state pauses this request, not a pool thread
            state = await aget(body.call_id, token, x_caller_sid) if aget else callstate.get_state(body.call_id, token, x_caller_sid)
            join_call(body.call_id, state.get("traceparent"))   # call-state accepted the credential: this request joins the call's trace
            if state.get("state") == "ended":
                raise PermissionError
        except PermissionError:
            done(body.call_id, "forbidden", started)
            return JSONResponse({"detail": "forbidden"}, status_code=403)
        except Exception as e:   # unreachable, slow or malformed: refuse, never assume a tier
            log.warning("call_id=%s call-state check failed: %s", body.call_id, type(e).__name__)
            done(body.call_id, "callstate_unavailable", started)
            return JSONResponse({"detail": "call state unavailable"}, status_code=503)
        if ground is not None:
            return await search_grounded(body, state, started, x_synapse_agent)
        return await run_in_threadpool(search_with, body, state, started, x_synapse_agent)

    def agent_scope(state: dict, x_synapse_agent: str) -> tuple[str, RetrievalSettings]:
        label = state["agent"] if isinstance(state.get("agent"), str) else x_synapse_agent   # the call's own agent; the header only when call state sends none
        scope = label if SCOPE.fullmatch(label) else SHARED   # the agent label names the scope; any other value sees shared only
        return scope, current_settings().get(scope, RetrievalSettings())

    def builtin_search(ask: ground_router.Ask) -> gate.SearchResult:
        return index_for(ask.cfg).search(ask.query, ask.tier, ask.tag, ask.scope, ask.cfg.top_k, ask.cfg.method, ask.cfg.min_score)

    ground = ground_router.from_env(builtin_search)   # None unless KNOWLEDGE_GROUND_URL is set: then every path below is as it was

    def search_with(body: SearchBody, state: dict, started: float, x_synapse_agent: str):
        try:
            scope, cfg = agent_scope(state, x_synapse_agent)
            live = index_for(cfg)
            result = live.search(body.query, _tier(body.tier, str(state.get("state"))), tuple(body.tags) if body.tags else body.tag, scope, cfg.top_k,
                                 cfg.method, cfg.min_score)
        except Exception as e:
            log.warning("call_id=%s search failed: %s", body.call_id, type(e).__name__)
            done(body.call_id, "search_error", started)
            return JSONResponse({"detail": "search unavailable"}, status_code=503)
        return answer_body(body, state, started, scope, cfg, result, live)

    async def search_grounded(body: SearchBody, state: dict, started: float, x_synapse_agent: str):
        """The provider layer. Unavailable is a 503, which the worker says as its search-down line; a none is a normal not_in_context."""
        scope, cfg = agent_scope(state, x_synapse_agent)
        agent = state["agent"] if isinstance(state.get("agent"), str) and SCOPE.fullmatch(state["agent"]) else ""   # call state only: never the header
        ask = ground_router.Ask(body.query, _tier(body.tier, str(state.get("state"))), tuple(body.tags) if body.tags else body.tag, scope, cfg, agent)
        try:
            served = await ground.search(ask, ground_router.SEARCH_BUDGET_S - (time.perf_counter() - started))
        except Exception as e:
            log.warning("call_id=%s search failed: %s", body.call_id, e.reason if isinstance(e, Unavailable) else type(e).__name__)
            done(body.call_id, "ground_unavailable" if isinstance(e, Unavailable) else "search_error", started, by="none",
                 failed=e.reason if isinstance(e, Unavailable) else "error")
            return JSONResponse({"detail": "search unavailable"}, status_code=503)
        return await run_in_threadpool(answer_body, body, state, started, scope, cfg, served.result, None, served)   # trimming tokenizes the evidence

    def answer_body(body: SearchBody, state: dict, started: float, scope: str, cfg: RetrievalSettings, result: gate.SearchResult,
                    live: KnowledgeBackend | None, served: ground_router.Served | None = None):
        """The /search answer. No live index (the provider layer served it): no semantic answer cache, which needs its embedder."""
        done(body.call_id, result.status, started, result.gate_score, [p.passage_id for p, _ in result.passages], ",".join(body.tags) if body.tags else body.tag, scope, cfg.top_k,
             served.by if served else "", served.primary_error if served else "")
        out = response_body(result, body.query, count_tokens, settings=cfg)
        if live is not None and body.cache_key and cache_on(cfg) and state.get("state") == "unverified" and result.status == "ok" and not out["low_confidence"] and not body.tag:
            try:
                hit = cache.get(cache_key(scope, body.cache_key, body.tags, live.version), live.embed_query(body.query), cfg.cache_similarity, body.query)
            except Exception as e:   # the cache never fails a search
                log.warning("call_id=%s answer cache failed: %s", body.call_id, type(e).__name__)
                hit = None
            if hit and set(hit["cited"]) <= {p.passage_id for p, _ in result.passages}:
                out["cached"] = hit
            log.info("call_id=%s answer_cache=%s", body.call_id, "hit" if "cached" in out else "miss")
        return out

    @app.post("/answers")
    def store_answer(body: AnswerRecord, request: Request, authorization: str = Header(""), x_caller_sid: str = Header("")):
        nonlocal last_purge
        token = authorization.removeprefix("Bearer ")
        try:
            if not token or len(token) > MAX_TOKEN:
                raise PermissionError
            state = callstate.get_state(body.call_id, token, x_caller_sid)
        except PermissionError:
            return JSONResponse({"detail": "forbidden"}, status_code=403)
        except Exception as e:
            log.warning("call_id=%s answer: call-state check failed: %s", body.call_id, type(e).__name__)
            return JSONResponse({"detail": "call state unavailable"}, status_code=503)
        body = body.model_copy(update={"created_at": datetime.now(UTC).isoformat(timespec="seconds")})   # retention and order follow this service's clock, never the worker's
        if body.trace_id is None:   # the worker sends traceparent: its trace is the record's
            ctx = trace.get_current_span(extract(request.headers)).get_span_context()
            if ctx.is_valid:
                body = body.model_copy(update={"trace_id": f"{ctx.trace_id:032x}"})
        try:
            stored = answer_log.add(body)
            if time.monotonic() - last_purge >= PURGE_EVERY:
                last_purge = time.monotonic()
                answer_log.purge()
        except Exception:
            log.warning("call_id=%s answer record not stored", body.call_id)
            return JSONResponse({"detail": "answer log unavailable"}, status_code=503)
        if stored:
            try:
                remember(body, str(state.get("state")))
            except Exception as e:
                log.warning("call_id=%s answer not cached: %s", body.call_id, type(e).__name__)
        return {"stored": stored}

    @app.get("/answers")
    def list_answers(call_id: Annotated[str | None, Query(pattern=CALL_ID)] = None, unreviewed: bool = False,
                     limit: Annotated[int, Query(ge=1, le=LIST_CAP)] = 50):
        """Newest first, at most `limit` (never above LIST_CAP). Read-only; the console identity only (the policy table)."""
        try:
            rows = answer_log.list(call_id=call_id, unreviewed=unreviewed, limit=limit, newest_first=True)
        except Exception as e:
            log.warning("answer log list failed: %s", type(e).__name__)
            return JSONResponse({"detail": "answer log unavailable"}, status_code=503)
        return {"answers": [answer_view(a, False) for a in rows]}

    @app.get("/answers/misses")
    def answer_misses(agent: Annotated[str | None, Query(pattern=r"^[a-z][a-z0-9_]{0,39}$")] = None,
                      reason: Literal[MISS_REASONS] | None = None):  # type: ignore[valid-type]
        """Counts by reason and tag over the last MISS_DAYS days and the newest rows, questions masked. Read-only; the console identity only."""
        try:
            out = answer_log.misses(agent=agent, reason=reason)
        except Exception as e:
            log.warning("answer log misses failed: %s", type(e).__name__)
            return JSONResponse({"detail": "answer log unavailable"}, status_code=503)
        return out | {"rows": [r | {"question": mask_display(r["question"])} for r in out["rows"]]}

    @app.get("/answers/{answer_id}")
    def get_answer(answer_id: str):
        try:
            row = answer_log.get(answer_id) if ANSWER_ID.fullmatch(answer_id) else None
        except Exception as e:
            log.warning("answer log read failed: %s", type(e).__name__)
            return JSONResponse({"detail": "answer log unavailable"}, status_code=503)
        if row is None:   # a malformed id and a missing one look the same
            return JSONResponse({"detail": "not found"}, status_code=404)
        return answer_view(row, True)

    @app.post("/answers/{answer_id}/review")
    def review_answer(answer_id: str, body: ReviewBody):
        """Latest wins. The write bearer only (WriteGate); the answer carries no reviewer and no note."""
        try:
            if not ANSWER_ID.fullmatch(answer_id):
                raise KeyError(answer_id)
            reviewed_at = answer_log.review(answer_id, body.verdict, body.reviewer, body.note)
        except KeyError:   # a malformed id and a missing one look the same
            return JSONResponse({"detail": "not found"}, status_code=404)
        except ValueError:
            return JSONResponse({"detail": "invalid request"}, status_code=422)
        except Exception as e:
            log.warning("answer review failed: %s", type(e).__name__)
            return JSONResponse({"detail": "answer log unavailable"}, status_code=503)
        if body.verdict == "incorrect":
            cache.drop(answer_id)
            try:
                if source := (answer_log.get(answer_id) or {}).get("cache_source"):   # a hit record: the cached answer it served
                    cache.drop(source)
            except Exception as e:
                log.warning("answer review: cache source lookup failed: %s", type(e).__name__)
        log.info("answer review answer_id=%s verdict=%s", answer_id, body.verdict)
        return {"answer_id": answer_id, "review": {"verdict": body.verdict, "reviewed_at": reviewed_at}}

    index_lock = threading.Lock()   # around every swap of the live index, so a rebuild and a withdraw's drop never undo each other

    def reindex() -> None:
        nonlocal index
        if rebuild is None:
            raise RuntimeError("no rebuild")   # approve then leaves the draft where it was
        with index_lock:
            index = rebuild()   # one reference swap: a search in flight keeps the old index

    retry = False   # set by an edition's double fault: the next documents request retries the rebuild once

    def retry_rebuild() -> None:
        """Off the call path: the console's refresh after the 503 lands here. Under the store lock, so no approve or withdraw interleaves."""
        nonlocal retry
        if not retry:
            return
        retry = False
        try:
            with docstore.lock:
                reindex()
            log.warning("index rebuilt after an edition rollback failure")
        except Exception:
            log.error("index rebuild retry failed: the edition is live after a restart")

    def refused(e: DocRefused) -> JSONResponse:
        code = 404 if e.reason == "not found" else 503 if e.reason in ("write failed", "rollback failed") else 422
        return JSONResponse({"detail": e.reason}, status_code=code)

    @app.get("/documents")
    def list_documents():
        retry_rebuild()
        return {"documents": docstore.list()}

    @app.get("/documents/{doc_id}")
    def get_document(doc_id: str):
        retry_rebuild()
        try:
            return docstore.get(doc_id)
        except DocRefused as e:
            return refused(e)

    @app.post("/documents")
    def upload_document(body: UploadBody):
        try:
            out = docstore.upload(body.filename, body.content_b64, body.audience, date.today(), tuple(body.tags))
        except DocRefused as e:
            log.info("document upload refused reason=%s", e.reason)
            return refused(e)
        log.info("document uploaded id=%s sha=%s bytes=%d", out["id"], out["upload_sha256"], out["upload_bytes"])
        return out

    @app.post("/documents/{doc_id}/approve")
    def approve_document(doc_id: str, body: ApproveBody):
        nonlocal index, retry
        try:
            out = docstore.approve(doc_id, body.approved_by, reindex, body.supersedes)
        except DocRefused as e:
            if e.reason == "rollback failed":   # the edition is complete on disk but the rebuild failed: stop citing the old one now
                with index_lock:
                    index = index.without(body.supersedes)
                retry = True
                timer = threading.Timer(RETRY_AFTER_S, retry_rebuild)   # callers get "not in context" until the new edition is indexed
                timer.daemon = True
                timer.start()
                log.error("document edition rollback failed id=%s supersedes=%s", doc_id, body.supersedes)   # both matched to file names by the store
            else:
                log.info("document approve refused reason=%s", e.reason)   # no id: a path parameter is the caller's text
            return refused(e)
        log.info("document approved id=%s by=%s%s", out["id"], body.approved_by, f" supersedes={body.supersedes}" if body.supersedes else "")
        return out

    @app.post("/documents/{doc_id}/withdraw")
    def withdraw_document(doc_id: str, body: WithdrawBody):
        nonlocal index
        try:
            out = docstore.withdraw(doc_id, body.withdrawn_by, reindex)
        except DocRefused as e:
            if e.reason == "rollback failed":   # the file is withdrawn but the rebuild failed: stop citing it now, not at restart
                with index_lock:
                    index = index.without(doc_id)
                log.error("document withdraw rollback failed id=%s", doc_id)   # the store matched the id to a file name: not free text
            else:
                log.info("document withdraw refused reason=%s", e.reason)   # no id: a path parameter is the caller's text
            return refused(e)
        log.info("document withdrawn id=%s by=%s", out["id"], body.withdrawn_by)
        return out

    @app.delete("/documents/{doc_id}")
    def reject_document(doc_id: str):
        try:
            docstore.reject(doc_id)
        except DocRefused as e:
            return refused(e)
        return {"rejected": True}

    return app
