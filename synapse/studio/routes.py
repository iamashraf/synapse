"""The route table and the app builder. ROUTES is the one list: the app is built from it, check_routes reads it and the
API document is generated from it."""
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any, Literal

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response, StreamingResponse
from pydantic import BaseModel, ValidationError
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as StarletteHTTPException

from synapse.audit.chain import AuditUnavailable
from synapse.policy.model import Decision, Resource, Subject
from synapse.policy.routes import RouteSpec
from synapse.policy.service import Decider, DecisionGuard, ListenerGate, check_routes, event_from_decision, route_key
from synapse.providers.config import config_sha
from synapse.studio import policy_rows
from synapse.studio.api import jobs as jobs_api
from synapse.studio.api import lifecycle as lifecycle_api
from synapse.studio.api import red_team as red_team_api
from synapse.studio.api.errors import ApiError, api_error_for_status, error_response, request_id_of
from synapse.studio.api.idem import Idempotency
from synapse.studio.api.page import PageParams, page_params
from synapse.studio.api.staff import StaffContext
from synapse.tracing import make_provider, trace_requests, use_moments

BASE = "/internal/studio/v1"
BODY_CAPS = {"small": 8 * 1024, "layout": 16 * 1024, "document": 64 * 1024,
             "report": 256 * 1024}  # an eval report: ~100 trials of <=~2.5 KB after the worker trims each to RUN_TEXT_CAP


@dataclass(frozen=True)
class Route:
    method: str
    path: str
    action: str
    handler: str
    request: type[BaseModel] | None = None
    response: type[BaseModel] | None = None
    principal: Literal["staff", "machine"] = "staff"  # machine: the peer identity is the subject (runner, assistant, owner-cli)
    body_cap: int = BODY_CAPS["small"]
    idempotent: bool = False


ROUTES: tuple[Route, ...] = (
    Route("GET", "/healthz", "health.read", "health", principal="machine"),
    # the builder assistant. Handlers live in synapse/studio/api/assistant.py
    Route("POST", BASE + "/assistant/sessions", "studio.assistant_use", "assistant_session_create"),
    Route("GET", BASE + "/assistant/sessions/{sid}", "studio.assistant_use", "assistant_session_get"),
    Route("DELETE", BASE + "/assistant/sessions/{sid}", "studio.assistant_use", "assistant_session_end"),
    Route("POST", BASE + "/assistant/sessions/{sid}/messages", "studio.assistant_use", "assistant_message_post",
          body_cap=BODY_CAPS["document"]),
    Route("GET", BASE + "/assistant/sessions/{sid}/messages", "studio.assistant_use", "assistant_messages"),
    Route("GET", BASE + "/assistant/sessions/{sid}/events", "studio.assistant_use", "assistant_events"),
    Route("GET", BASE + "/assistant/sessions/{sid}/proposals", "studio.assistant_use", "assistant_proposals"),
    Route("GET", BASE + "/assistant/sessions/{sid}/proposals/{pid}", "studio.assistant_use", "assistant_proposal"),
    Route("POST", BASE + "/assistant/sessions/{sid}/proposals/{pid}/accept", "studio.assistant_use", "assistant_accept"),
    Route("POST", BASE + "/assistant/sessions/{sid}/proposals/{pid}/reject", "studio.assistant_use", "assistant_reject"),
    Route("POST", BASE + "/assistant/sessions/{sid}/gate-requests/{rid}/confirm", "studio.submit", "assistant_confirm"),
    Route("POST", BASE + "/assistant/tools/{tool}", "studio.assistant_use", "assistant_tool", principal="machine",
          body_cap=BODY_CAPS["document"]),
    Route("GET", BASE + "/assistant/status", "studio.read", "assistant_status"),
    # staff review of a draft: read it whole (submit is lc_publish). Handlers live in synapse/studio/api/drafts.py
    Route("GET", BASE + "/drafts/{kind}/{name}", "studio.read", "draft_get"),
    # the job queue, and the worker's port over HTTP. Handlers live in synapse/studio/api/jobs.py
    Route("POST", BASE + "/jobs", "studio.job_work", "job_submit", request=jobs_api.SubmitBody, principal="machine"),
    Route("GET", BASE + "/jobs/{jid}", "studio.job_work", "job_status", principal="machine"),
    Route("POST", BASE + "/jobs/claim", "studio.job_work", "job_claim", request=jobs_api.ClaimBody, principal="machine"),
    Route("POST", BASE + "/jobs/{jid}/report", "studio.job_work", "job_report", request=jobs_api.ReportBody, principal="machine",
          body_cap=BODY_CAPS["report"]),
    Route("POST", BASE + "/assistant/port/{op}", "studio.job_work", "port_call", request=jobs_api.PortBody, principal="machine",
          body_cap=BODY_CAPS["document"]),
    # the improvement loop (synapse/studio/improve.py): read a live agent, propose new prompt fields as a candidate
    Route("POST", BASE + "/agents/{name}/proposal/base", "studio.job_work", "proposal_base", principal="machine"),
    Route("POST", BASE + "/agents/{name}/proposal", "studio.job_work", "proposal", request=jobs_api.ProposalBody,
          principal="machine", body_cap=BODY_CAPS["small"]),
    # a staff member queues call findings for the loop (console "propose improvement"); studio-assistant claims them
    Route("POST", BASE + "/agents/{name}/proposal/request", "studio.propose", "proposal_request",
          request=jobs_api.ProposalRequestBody, body_cap=BODY_CAPS["layout"]),
    # the lifecycle. Handlers live in synapse/studio/api/lifecycle.py
    Route("GET", BASE + "/blocks", "studio.read", "lc_blocks"),
    Route("GET", BASE + "/blocks/{kind}/{name}", "studio.read", "lc_block"),
    Route("GET", BASE + "/blocks/{kind}/{name}/schema", "studio.read", "lc_form"),
    Route("GET", BASE + "/blocks/{kind}/{name}/draft", "studio.read", "lc_draft_get"),
    Route("PUT", BASE + "/blocks/{kind}/{name}/draft", "studio.draft", "lc_draft_put", request=lifecycle_api.DraftBody,
          body_cap=BODY_CAPS["document"]),
    Route("DELETE", BASE + "/blocks/{kind}/{name}/draft", "studio.draft", "lc_draft_delete"),
    Route("POST", BASE + "/blocks/{kind}/{name}/draft/test", "studio.draft", "lc_draft_test"),
    Route("POST", BASE + "/blocks/{kind}/{name}/publish", "studio.submit", "lc_publish", idempotent=True),
    Route("GET", BASE + "/blocks/{kind}/{name}/versions", "studio.read", "lc_versions"),
    Route("GET", BASE + "/blocks/{kind}/{name}/versions/{v}", "studio.read", "lc_version"),
    Route("GET", BASE + "/blocks/{kind}/{name}/diff", "studio.read", "lc_diff"),
    Route("POST", BASE + "/blocks/{kind}/{name}/versions/{v}/gate", "studio.submit", "lc_gate_run",
          request=lifecycle_api.ConfirmBody),
    Route("GET", BASE + "/blocks/{kind}/{name}/versions/{v}/gate", "studio.read", "lc_gate_get"),
    Route("GET", BASE + "/blocks/{kind}/{name}/versions/{v}/gate/events", "studio.read", "lc_gate_events"),
    Route("POST", BASE + "/blocks/{kind}/{name}/versions/{v}/promote/test", "studio.submit", "lc_promote_test"),
    Route("POST", BASE + "/blocks/{kind}/{name}/versions/{v}/promote/canary", "studio.activate", "lc_promote_canary",
          request=lifecycle_api.CanaryBody),
    Route("POST", BASE + "/blocks/{kind}/{name}/versions/{v}/promote/live", "studio.activate", "lc_promote_live",
          idempotent=True),
    Route("POST", BASE + "/blocks/{kind}/{name}/versions/{v}/approve", "studio.approve", "lc_approve"),
    Route("POST", BASE + "/blocks/{kind}/{name}/versions/{v}/reject", "studio.reject", "lc_reject",
          request=lifecycle_api.RejectBody),
    Route("POST", BASE + "/blocks/{kind}/{name}/rollback", "studio.rollback", "lc_rollback",
          request=lifecycle_api.RollbackBody, idempotent=True),
    Route("POST", BASE + "/blocks/{kind}/{name}/versions/{v}/retire", "studio.retire", "lc_retire",
          request=lifecycle_api.ReasonBody),
    Route("POST", BASE + "/blocks/{kind}/{name}/versions/{v}/disable", "studio.disable", "lc_disable",
          request=lifecycle_api.ReasonBody),
    Route("GET", BASE + "/blocks/agent/{name}/impact", "studio.read", "lc_impact"),
    Route("POST", BASE + "/blocks/agent/{name}/impact-seen", "studio.impact_seen", "lc_impact_seen"),
    Route("GET", BASE + "/blocks/{kind}/{name}/history", "studio.read", "lc_history"),
    Route("GET", BASE + "/flow-catalogue", "studio.read", "flow_catalogue"),
    Route("GET", BASE + "/kill-switch", "studio.read", "lc_kill_get"),
    Route("PUT", BASE + "/kill-switch", "studio.kill_switch", "lc_kill_put", request=lifecycle_api.KillBody),
    # red team. Handlers live in synapse/studio/api/red_team.py
    Route("GET", BASE + "/red-team/templates", "studio.read", "rt_templates"),
    Route("GET", BASE + "/blocks/agent/{name}/red-team/platform", "studio.read", "rt_platform"),
    Route("POST", BASE + "/blocks/agent/{name}/red-team/run", "studio.red_team_run", "rt_run"),
    Route("POST", BASE + "/blocks/agent/{name}/versions/{v}/red-team/{test}/waive", "studio.red_team_waive", "rt_waive",
          request=red_team_api.WaiveBody),
    Route("GET", BASE + "/blocks/agent/{name}/versions/{v}/red-team/history", "studio.read", "rt_history"),
    Route("GET", BASE + "/blocks/agent/{name}/versions/{v}/red-team/compare", "studio.read", "rt_compare"),
)
HANDLERS: dict[str, Callable[["Call"], Any]] = {}


def handler(name: str):
    def register(fn):
        if name in HANDLERS:
            raise ValueError(f"duplicate handler {name}")
        HANDLERS[name] = fn
        return fn
    return register


@dataclass(frozen=True)
class Reply:
    body: dict
    status: int = 200
    headers: Mapping[str, str] = field(default_factory=dict)


@handler("health")
def _health(call: "Call") -> Reply:
    call.authorize()
    return Reply({"status": "ok", "config_sha": config_sha()})  # the model config it reads: compare with this one; only studio serves it


class Call:
    """What a handler gets: the subject, the parsed body, the path and the way to ask the policy. Handlers are plain
    functions; they call `authorize` with the facts they read, before they change anything."""

    def __init__(self, app_state: "Services", request: Request, route: Route, subject: Subject, body: BaseModel | None, raw: bytes):
        self.s, self.request, self.route, self.subject, self.body, self.raw = app_state, request, route, subject, body, raw
        self.path: Mapping[str, str] = request.path_params
        self.decision: Decision | None = None

    @property
    def studio(self):
        return self.s.studio

    def authorize(self, attrs: Mapping[str, Any] | None = None) -> Decision:
        d = self.s.decider.decide(self.request, self.subject, self.route.action, Resource("studio", attrs=dict(attrs or {})),
                                  self.s.decider.ctx())
        if not d.allow:
            raise ApiError(403, "forbidden", rule_id=d.rule_id, reason=d.reason)
        self.decision = d
        return d

    def page(self) -> PageParams:
        q = self.request.query_params
        try:
            return page_params(int(q.get("limit", 25)), q.get("after"))
        except ValueError:
            raise ApiError(422, "bad_request") from None

    def once(self, fn: Callable[[], Reply]) -> Reply:
        """Run fn once per Idempotency-Key: a repeat with the same body returns the first result. Call after `authorize`."""
        key = self.request.headers.get("idempotency-key")
        if not self.route.idempotent or key is None:
            return fn()
        key = self.s.idem.check_key(key)
        scope = f"{self.subject.user}|{self.route.method} {self.route.path}|{sorted(self.path.items())}"
        if (hit := self.s.idem.claim(scope, key, self.raw)) is not None:  # claimed before fn runs: a parallel duplicate never runs it twice
            return Reply(hit.body, hit.status, {"Idempotent-Replay": "true"})
        try:
            reply = fn()
        except BaseException:
            self.s.idem.drop(scope, key)
            raise
        self.s.idem.record(scope, key, reply.status, reply.body)
        return reply


@dataclass(frozen=True)
class Services:
    studio: Any
    staff: StaffContext
    decider: Decider
    idem: Idempotency
    assistant: Any = None  # synapse.studio.api.assistant.AssistantServices


def studio_decider(chain, *, strict_identity: bool = True, **kw) -> Decider:
    """The decider for this service: the production rules plus the studio rows."""
    return Decider("studio", chain=chain, strict_identity=strict_identity, rules=policy_rows.RULES,
                   actions=policy_rows.ACTIONS, sha=policy_rows.policy_sha256(), **kw)


def _specs(routes: tuple[Route, ...]) -> dict[str, RouteSpec]:
    return {f"{r.method} {r.path}": RouteSpec(r.action, frozenset({"internal"})) for r in routes}


async def _read_body(request: Request, cap: int) -> bytes:
    declared = request.headers.get("content-length")
    if declared is not None and (not declared.isdigit() or int(declared) > cap):
        raise ApiError(413, "too_large")
    body = b""
    async for chunk in request.stream():
        body += chunk
        if len(body) > cap:
            raise ApiError(413, "too_large")
    return body


def _deny_no_staff(s: Services, request: Request, route: Route) -> None:
    """A request with no staff subject is refused and the refusal is audited as a denied decision."""
    peer = request.scope.get("state", {}).get("peer")
    d = Decision(False, route.action, "P29", "identity not allowed", "-")
    try:
        if s.decider.chain is not None:
            s.decider.chain.write(event_from_decision(d, Subject(identity=peer, listener="internal"), kind="decision"))
    except AuditUnavailable as e:
        s.decider.degrade(e)
    raise ApiError(401, "no_staff")


def _endpoint(s: Services, route: Route, handlers: Mapping[str, Callable[[Call], Any]]):
    fn = handlers[route.handler]
    changing = s.decider.actions[route.action].state_changing

    async def endpoint(request: Request) -> Response:
        # every audit write runs off the loop: the chain fsyncs under a lock that threadpool handlers also hold
        if route.principal == "staff":
            subject = s.staff.subject(request)
            if subject is None:
                await run_in_threadpool(_deny_no_staff, s, request, route)
        else:
            subject = await run_in_threadpool(s.decider.subject, request, audience=None, bound_call=None)
        body, raw = None, b""
        if route.request is not None and request.headers.get("content-type", "").split(";")[0].strip().lower() != "application/json":
            raise ApiError(415, "unsupported_media_type")
        if route.method in ("POST", "PUT", "PATCH"):  # the raw bytes also key the idempotency check
            raw = await _read_body(request, route.body_cap)
        if route.request is not None:
            try:
                body = route.request.model_validate_json(raw)  # extra="forbid" models: a server-owned field is a 422
            except ValidationError:
                raise ApiError(422, "bad_request") from None
        call = Call(s, request, route, subject, body, raw)
        try:
            reply = await run_in_threadpool(fn, call)
        except ApiError as e:
            if changing and call.decision is not None:
                await run_in_threadpool(s.decider.outcome, request, subject, route.action, ok=False, reason="not permitted")
            raise e
        if isinstance(reply, StreamingResponse):  # a feed (api/feeds.py): the handler already authorised and took its slot
            return reply
        if not isinstance(reply, Reply):
            reply = Reply(reply)
        out = reply.body
        if route.response is not None:
            out = route.response.model_validate(out).model_dump(mode="json")  # never more than the response model
        if changing and call.decision is not None:
            await run_in_threadpool(s.decider.outcome, request, subject, route.action, ok=True, reason="allowed")
        return JSONResponse(out, status_code=reply.status, headers=dict(reply.headers))
    return endpoint


class _StudioGate(ListenerGate):
    """ListenerGate, but an unknown path gets the studio error shape instead of the library's plain 404."""

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and route_key(self.starlette_app, scope) is None:
            rid = scope.get("state", {}).get("request_id", "0" * 32)
            return await error_response(ApiError(404, "not_found"), rid)(scope, receive, send)
        await super().__call__(scope, receive, send)


class _RequestId:
    """Pure ASGI: sets the request id before anything runs and puts it on every response."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        rid = uuid.uuid4().hex
        scope.setdefault("state", {})["request_id"] = rid

        async def with_id(message):
            if message["type"] == "http.response.start":
                message.setdefault("headers", []).append((b"x-request-id", rid.encode()))
            await send(message)

        await self.app(scope, receive, with_id)


def build_app(studio, staff: StaffContext, *, decider: Decider, routes: tuple[Route, ...] = ROUTES,
              handlers: Mapping[str, Callable[[Call], Any]] | None = None, ports: Mapping[int, str] | None = None,
              assistant: Any = None, tracer_provider=None) -> FastAPI:
    """Docs off; strict identity; every route decided and audited; check_routes refuses a route with no spec."""
    handlers = HANDLERS if handlers is None else handlers
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    s = Services(studio, staff, decider, Idempotency(studio.store, studio.clock), assistant)
    for r in routes:
        if r.action not in decider.actions or r.handler not in handlers:
            raise ValueError(f"route {r.method} {r.path} has no policy action or handler")
        app.add_api_route(r.path, _endpoint(s, r, handlers), methods=[r.method], include_in_schema=False)

    @app.exception_handler(ApiError)
    async def _api(request: Request, e: ApiError):
        return error_response(e, request_id_of(request))

    @app.exception_handler(StarletteHTTPException)
    async def _http(request: Request, e: StarletteHTTPException):  # also the decider's 401 and 503
        return error_response(api_error_for_status(e.status_code), request_id_of(request))

    @app.exception_handler(RequestValidationError)
    async def _validation(request: Request, e: RequestValidationError):
        return error_response(ApiError(422, "bad_request"), request_id_of(request))

    @app.exception_handler(Exception)
    async def _unexpected(request: Request, e: Exception):  # fixed text: no exception message ever leaves
        return error_response(ApiError(500, "internal_error"), request_id_of(request))

    specs = _specs(routes)
    check_routes(app, specs)
    app.add_middleware(DecisionGuard, starlette_app=app, routes=specs, decider=decider)
    app.add_middleware(_StudioGate, starlette_app=app, routes=specs, ports=dict(ports or {8443: "internal"}))
    app.add_middleware(_RequestId)
    if provider := tracer_provider or make_provider("studio"):
        # a Builder chat is the only studio request that belongs to a trace: it exports once its route joins the chat's trace
        trace_requests(app, "studio", provider, paths=(BASE + "/assistant/sessions",))
        use_moments(provider)
    return app


from synapse.studio.api import assistant as _assistant  # noqa: E402  (registers the assistant handlers; needs the names above)

from synapse.studio.api import drafts as _drafts  # noqa: E402
from synapse.studio.api import feeds as _feeds  # noqa: E402

for _part in (_assistant, jobs_api, lifecycle_api, red_team_api, _drafts, _feeds):
    for _name, _fn in _part.HANDLERS.items():
        handler(_name)(_fn)  # a name two modules both define is refused
