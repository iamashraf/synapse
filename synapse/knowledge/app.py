"""Knowledge search service: tier and agent from call state, the grounding providers' evidence as numbered passages. Logs carry no query text.

The answer log routes are in answer_routes, the document routes in doc_routes, the ASGI gates in gates."""
import asyncio
import contextlib
import logging
import os
import re
import threading
import time
from collections.abc import Callable
from datetime import date
from typing import Annotated, Literal

from fastapi import FastAPI, Header, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from opentelemetry import trace
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictInt,
    StringConstraints,
    field_validator,
    model_validator,
)
from starlette.concurrency import run_in_threadpool

from synapse.knowledge import result as gate
from synapse.knowledge.answer_routes import add_answer_routes
from synapse.knowledge.answerlog import AnswerLog, db_path
from synapse.knowledge.approved import ApprovedTexts
from synapse.knowledge.callstate_client import CallStateClient, HttpCallState
from synapse.knowledge.doc_routes import add_document_routes, store_dirs
from synapse.knowledge.docstore import DocStore
from synapse.knowledge.editions import EditionTable
from synapse.knowledge.gates import (
    MAX_TOKEN,
    BearerShape,
    ReadGate,
    RouteBodyLimit,
    WriteGate,
    read_token_from_env,
    write_token_from_env,
)
from synapse.knowledge.ground import router as ground_router
from synapse.knowledge.ground.config import OUTER_QUERY_CHARS
from synapse.knowledge.ground.mapping import Unavailable
from synapse.knowledge.domain_pack import Tag, TagSet
from synapse.knowledge.ground.provider import CALLER_LEFT
from synapse.knowledge.passages import SCOPE, SHARED
from synapse.knowledge.pastrange import PastRange
from synapse.knowledge.purge_routes import add_purge_routes
from synapse.knowledge.settings import RetrievalSettings, load_settings
from synapse.knowledge.sync.engine import SyncEngine
from synapse.knowledge.sync.purge import PurgeEngine
from synapse.knowledge.trim import PASSAGE_TOKEN_CAP, trim_passage
from synapse.tracing import join_call, make_provider, trace_requests

log = logging.getLogger("synapse.knowledge")
VERIFIED_STATES = {"verified", "voice_verified", "strong_verified"}
CALLER_GONE_MARGIN_S = 0.2   # a disconnect this close to the worker's own wait counts as its timeout; a guess at the hop time, to be checked live
NO_EDITION_DETAIL = "no edition in that period"   # the 404 of a past-period ask the host's editions do not reach back to (mirrored in workers/knowledge_client.py)


def _plain_date(v):
    """Only YYYY-MM-DD: pydantic would also read a timestamp number or a date-time as a date, and a time of day is not a UTC date."""
    if v is not None and not (isinstance(v, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", v)):
        raise ValueError("a date must be YYYY-MM-DD")
    return v


class PastBody(BaseModel):
    """The period a past question names, decided by the worker from the caller's own words (the service sees only masked text, where a year is withheld). Empty: no period named."""
    model_config = ConfigDict(extra="forbid")
    start: date | None = None
    end: date | None = None

    @field_validator("start", "end", mode="before")
    @classmethod
    def _plain(cls, v):
        return _plain_date(v)

    @model_validator(mode="after")
    def _ordered(self):
        if self.start and self.end and self.start > self.end:
            raise ValueError("start is after end")
        return self


class SearchBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    call_id: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_-]{1,64}$")]
    query: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=OUTER_QUERY_CHARS)]
    tier: Literal["unverified", "verified"]
    tag: Tag | None = None   # a topic tag for a near-miss question; an unknown one is a 422
    tags: TagSet | None = Field(None, min_length=1)   # a set: a passage with any one of them matches
    as_of: date | None = None   # a past-period question about one UTC date (contract v0.4 E9); no caller sends it yet
    include_superseded: StrictBool = False   # a past-period question without a date (E11)
    past: PastBody | None = None   # a past-period question the worker read from the caller's words, with its period (E21)
    budget_ms: StrictInt | None = Field(None, ge=1, le=60_000)   # what the worker will still wait for this search: a follow-up's second search gets what the first left
    speculative: StrictBool = False   # begun before the turn needs it: refused as busy when the provider's slot is taken, never queued

    @field_validator("as_of", mode="before")
    @classmethod
    def _plain(cls, v):
        return _plain_date(v)


def _tier(body_tier: str, state: str) -> str:
    state_tier = "verified" if state in VERIFIED_STATES else "unverified"   # any unknown state is unverified
    return "verified" if body_tier == state_tier == "verified" else "unverified"


def response_body(result: gate.SearchResult, query: str, count_tokens: Callable[[str], int], cap: int = PASSAGE_TOKEN_CAP,
                  settings: RetrievalSettings = RetrievalSettings()) -> dict:
    """The /search answer: each passage trimmed to `cap` tokens around the query, except one the provider sized to the evidence budget."""
    passages = []
    for n, (p, s) in enumerate(result.passages, 1):
        text = p.text if p.sized else trim_passage(p.text, query, cap, count_tokens)   # sized, also over budget: the provider's span is the answer's, mapping's MAX_ITEM_CHARS bounds it
        if p.superseded_by:   # the period is part of the text the reply is checked against, and the reply must say it (a sentence that cites an old edition names its period)
            until = f"until {p.valid_until}" if p.valid_until else "end date unknown"
            text = f"[Old edition, in force from {p.effective_date} {until}. Say this period when you use it.] {text}"
        passages.append({"n": n, "passage_id": p.passage_id, "document": p.document, "doc_id": p.doc_id, "heading_path": p.heading_path, "audience": p.audience,
                         "effective_date": p.effective_date, "superseded_by": p.superseded_by, "tags": list(p.tags), "score": float(s),
                         "text": text, "tokens": count_tokens(text)})
    return {"status": result.status, "gate_score": result.gate_score, "passages": passages,
            "settings": settings.model_kwargs(),
            "low_confidence": result.status == "ok" and result.gate_score < gate.effective_threshold() + gate.LOW_CONFIDENCE_MARGIN}


def _file_sig(path: str | None) -> tuple[int, int] | None:
    try:
        st = os.stat(path) if path else None
    except OSError:
        return None
    return (st.st_mtime_ns, st.st_size) if st else None


def create_app(ground: ground_router.GroundRouter, count_tokens: Callable[[str], int], callstate: CallStateClient | None = None,
               answer_log: AnswerLog | None = None, settings: dict[str, RetrievalSettings] | None = None, read_token: str | None = None,
               write_token: str | None = None, docstore: DocStore | None = None, tracer_provider=None, sync: SyncEngine | None = None,
               purge: PurgeEngine | None = None) -> FastAPI:
    """`ground`: the grounding providers that answer every search. `count_tokens` measures the evidence PASSAGE_TOKEN_CAP trims."""
    docstore = docstore or DocStore(*store_dirs())
    docstore.recover()   # an edition a crash left half done is finished before any document request
    if purge:
        docstore.is_purged = purge.ledger.purged   # a purged id is never reused and a purged edition serves no text; set before the first snapshot
    ground.approved = ApprovedTexts(docstore)   # evidence is checked against the approved text (verify_evidence in the grounding file)
    docstore.purge_hooks.append(lambda _id: ground.forget())   # a purged text leaves the answer cache with the file, before the purge is acknowledged
    if sync:
        ground.withdrawn = sync.withdrawn_ids   # a search never returns evidence of a withdrawn document, from the first request on
        sync.snapshot()
    callstate = callstate or HttpCallState()
    ground.editions = EditionTable(docstore)   # the host's own dates for every edition: past answers are labelled by them, and a default ask never gets a replaced one
    ground.superseded = ground.editions.superseded_ids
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
    @contextlib.asynccontextmanager
    async def lifespan(_app):
        task = asyncio.create_task(sync.run()) if sync and sync.writers() else None   # the reconciler: at start, then on a timer
        purge_task = asyncio.create_task(purge.run()) if purge else None   # the purge retries and its proof, and the host copies a crash left (no provider is needed for those)
        yield
        for t in (task, purge_task):
            if t:
                t.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await t
        if purge:
            purge.close()
        if sync:
            sync.close()
        await ground.aclose()

    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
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
             scope: str = "-", top_k: int = 0, by: str = "", failed: str = "", route: str = "-", served: ground_router.Served | None = None) -> None:
        """by, failed, route: once a provider was asked: who answered, the code the provider failed with (a hidden outage still shows), and the route's name.
        served: the answer, for why the route and provider were chosen, the provider's time, its breaker and the evidence check."""
        log.info("call_id=%s status=%s gate_score=%s tag=%s passages=%s scope=%s top_k=%d%s ms=%.1f", call_id, status,
                 "-" if score is None else f"{score:.4f}", tag or "-", ",".join(ids) or "-", scope, top_k,
                 f" served={by} provider_error={failed or '-'} route={route} route_why={served.why if served else '-'} verify={served.verify if served else '-'}"
                 f" budget={served.budget if served and served.budget is not None else '-'} sized={sum(p.sized for p, _ in served.result.passages) if served else 0}"
                 if by else "", (time.perf_counter() - started) * 1000)
        span = trace.get_current_span()   # ids and scores only, never the query
        span.set_attribute("synapse.knowledge.gate_score", -1.0 if score is None else float(score))
        span.set_attribute("synapse.knowledge.tag", tag or "")
        span.set_attribute("synapse.knowledge.passages", ",".join(ids))
        if by:
            span.set_attribute("synapse.knowledge.route", route)
            span.set_attribute("synapse.knowledge.served", by)
            span.set_attribute("synapse.knowledge.provider_error", failed or "-")
        if served:
            span.set_attribute("synapse.knowledge.route_why", served.why)
            span.set_attribute("synapse.knowledge.provider_ms", round(served.provider_ms, 1))
            span.set_attribute("synapse.knowledge.wait_ms", round(served.wait_ms, 1))
            span.set_attribute("synapse.knowledge.breaker", served.breaker)
            span.set_attribute("synapse.knowledge.verify", served.verify)

    @app.get("/healthz")
    async def healthz():
        return {"status": "ok", "providers": ground.caps_loaded(), "mode": ground.mode}

    @app.get("/documents/_providers")   # the documents bearer (gates.WriteGate); "_" is not in a document id, so no id can shadow this route
    async def providers_view():
        return await ground.snapshot()

    @app.post("/search")
    async def do_search(body: SearchBody, request: Request, authorization: str = Header(""), x_caller_sid: str = Header("")):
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
        left = []
        mark = CALLER_LEFT.set(left)
        search = asyncio.ensure_future(search_grounded(body, state, started))   # the task copies the mark with the context
        CALLER_LEFT.reset(mark)
        gone = asyncio.ensure_future(disconnected(request))
        try:
            await asyncio.wait((search, gone), return_when=asyncio.FIRST_COMPLETED)
        finally:
            gone.cancel()
            if not search.done():   # the caller left: the provider request ends now and its slot frees (the slot's finally); no breaker hears of it
                waits = ground_router.SEARCH_BUDGET_S if body.budget_ms is None else body.budget_ms / 1000
                if time.perf_counter() - started < waits - CALLER_GONE_MARGIN_S:   # a disconnect at the worker's own wait is its timeout, not a caller that left
                    left.append(True)
                search.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await search
                done(body.call_id, "client_gone", started)
        return search.result() if not search.cancelled() else JSONResponse({"detail": "caller away"}, status_code=499)

    async def disconnected(request: Request) -> None:
        """Returns when the client closes the connection; the body is read already, so the next message is the disconnect."""
        while (await request.receive())["type"] != "http.disconnect":
            pass

    def agent_scope(state: dict) -> tuple[str, RetrievalSettings]:
        label = state["agent"] if isinstance(state.get("agent"), str) else ""   # the call's own agent, from call state only: a header chooses no route
        scope = label if SCOPE.fullmatch(label) else SHARED   # the agent label names the scope; any other value sees shared only
        return scope, current_settings().get(scope, RetrievalSettings())

    async def search_grounded(body: SearchBody, state: dict, started: float):
        """The provider layer. Unavailable is a 503, which the worker says as its search-down line; a none is a normal not_in_context."""
        scope, cfg = agent_scope(state)
        agent = state["agent"] if isinstance(state.get("agent"), str) and SCOPE.fullmatch(state["agent"]) else ""   # call state only: never the header
        window = (PastRange(body.as_of, body.as_of) if body.as_of else PastRange(body.past.start, body.past.end) if body.past else PastRange() if body.include_superseded else None)   # every past ask is held to its period (E21)
        ask = ground_router.Ask(body.query, _tier(body.tier, str(state.get("state"))), tuple(body.tags) if body.tags else body.tag, scope, cfg, agent,
                                body.as_of, body.include_superseded or body.past is not None, window, body.speculative)   # a question about the past asks for history, never for a date (v0.4 D9)
        route = ground.route_name(ask)
        try:
            budget = ground_router.SEARCH_BUDGET_S if body.budget_ms is None else min(ground_router.SEARCH_BUDGET_S, body.budget_ms / 1000 - ground_router.REPLY_S)
            served = await ground.search(ask, budget - (time.perf_counter() - started))
        except Exception as e:
            if isinstance(e, Unavailable) and e.reason == "query_too_long":   # the provider's limit: a refusal of the question, not an outage
                done(body.call_id, "query_too_long", started, by="none", failed=e.reason, route=route)
                return JSONResponse({"detail": "query too long"}, status_code=422)
            log.warning("call_id=%s search failed: %s", body.call_id, e.reason if isinstance(e, Unavailable) else type(e).__name__)
            done(body.call_id, "ground_unavailable" if isinstance(e, Unavailable) else "search_error", started, by="none",
                 failed=e.reason if isinstance(e, Unavailable) else "error", route=route)
            if isinstance(e, Unavailable) and e.reason == "no_edition_in_range":   # not an outage: the period is before the first edition on file
                return JSONResponse({"detail": NO_EDITION_DETAIL, "note": e.note}, status_code=404)
            if ask.as_of or ask.include_superseded:   # the past could not be read: said so, never "there is no such edition"
                return JSONResponse({"detail": "past edition could not be retrieved"}, status_code=503)
            return JSONResponse({"detail": "search unavailable", "reason": e.reason} if isinstance(e, Unavailable) else {"detail": "search unavailable"}, status_code=503)   # the fixed code lets the worker word a transient cause apart
        return await run_in_threadpool(answer_body, body, started, scope, cfg, served, route)   # trimming tokenizes the evidence

    def answer_body(body: SearchBody, started: float, scope: str, cfg: RetrievalSettings, served: ground_router.Served, route: str):
        result = served.result
        done(body.call_id, result.status, started, result.gate_score, [p.passage_id for p, _ in result.passages], ",".join(body.tags) if body.tags else body.tag, scope, cfg.top_k,
             served.by, served.primary_error, route, served)
        return response_body(result, body.query, count_tokens, settings=cfg) | {"route": route, "provider": served.provider, "route_why": served.why}

    add_answer_routes(app, answer_log or AnswerLog(db_path()), callstate, purge.ledger.purged_at if purge else None)
    add_document_routes(app, docstore, sync, purge, lambda fmt: ground.offers(fmt))   # looked up per upload: a router fake without offers serves every other route
    if purge:
        add_purge_routes(app, purge)
    return app
