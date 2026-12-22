"""The console gateway app: security headers, error shape, body cap, health and the static React build.

The OpenAPI document is committed at synapse/console/web/src/api/openapi.json for the UI's typed client.
Regenerate it after any route change: python -m synapse.console openapi
(the test suite fails while the file is stale).
"""
import asyncio
import dataclasses
import os
import re
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Sequence

from fastapi import APIRouter, FastAPI, Request
from fastapi.responses import FileResponse, HTMLResponse
from starlette.datastructures import MutableHeaders

from synapse.bodylimit import BodyLimit
from synapse.errlog import warn_limited
from synapse.pki.spec import IDENTITIES
from . import errors
from .audit import AuditWriter, JsonlAudit
from .auth import Ctx, NoSecondFactor, SecondFactor, build_router
from .sessions import Sessions
from .store import init
from .throttle import RateLimit, Throttle
from .users import Users
from . import agent_api, answers_api, prompts_api, audit_api, bootstrap, cost_api, customers_api, demo_api, documents_api, documents_models, documents_sync, erasure_api, health_api, monitor_api, names, retrieval_api, sim_api, reviews_api, studio_api, tools_api, transcribe_api, users_api
from . import performance
from .errors import ApiError
from .target_alerts import TargetAlerts
from .worker_alerts import WorkerAlerts
from synapse.prompts.registry import PROMPTS_ROOT
from . import explain_api
from .calls_api import CallsConfig, Watcher, build_router as build_calls_router, make_hub
from .flows_api import FlowsConfig, _adopt_refused, build_router as build_flows_router
from . import adopt

MAX_BODY = 1024 * 1024

# connect-src allows only the LiveKit ws/wss origin from LIVEKIT_WS_URL; anything else falls back to the default, so a bad value never widens the policy.
DEFAULT_LIVEKIT_WS = "ws://call.localhost:9980"
_LIVEKIT_WS = re.compile(r"wss?://[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)*(:([1-9][0-9]{0,3}|[1-5][0-9]{4}|6[0-4][0-9]{3}|65[0-4][0-9]{2}|655[0-2][0-9]|6553[0-5]))?")
_META_LIVEKIT = re.compile(r"(connect-src\s+(?:'|&#39;)self(?:'|&#39;)\s+)" + re.escape(DEFAULT_LIVEKIT_WS))


def livekit_ws(env=os.environ) -> str:
    v = env.get("LIVEKIT_WS_URL", "")
    return v if _LIVEKIT_WS.fullmatch(v) else DEFAULT_LIVEKIT_WS


def csp_for(ws: str) -> str:
    return ("default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; font-src 'self'; "
            f"connect-src 'self' {ws}; media-src 'self' blob:; worker-src 'none'; frame-src 'none'; "
            "frame-ancestors 'none'; form-action 'self'; base-uri 'none'; object-src 'none'; "
            "require-trusted-types-for 'script'; trusted-types 'none'")


LIVEKIT_WS = livekit_ws()
CSP = csp_for(LIVEKIT_WS)
HEADERS = {
    "Content-Security-Policy": CSP,
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cross-Origin-Opener-Policy": "same-origin",
    "Cross-Origin-Resource-Policy": "same-origin",
    "Permissions-Policy": "microphone=(self), camera=(), geolocation=()",
}

UNBUILT = """<!doctype html><html lang="en"><head><meta charset="utf-8"><title>Console not built</title></head>
<body><h1>The console is not built yet</h1><p>The web app has not been built into this server's web folder. The API is running.</p></body></html>"""


def _is_api(path: str) -> bool:
    return path == "/api" or path.startswith("/api/")


def secure(path: str, headers: MutableHeaders) -> None:
    for k in [k for k in headers.keys() if k.lower().startswith("access-control-")]:
        del headers[k]  # no CORS: the console is same-origin only
    for k, v in HEADERS.items():
        headers[k] = v
    if _is_api(path):
        headers["Cache-Control"] = "no-store"


class SecurityHeaders:
    """ASGI middleware: the headers go on every response, including errors and static files."""

    def __init__(self, app, hsts: bool = False):
        self.app, self.hsts = app, hsts

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)

        async def send_with(message):
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                secure(scope["path"], headers)
                if self.hsts:  # the cookie is Secure, so this is a TLS deployment
                    headers["Strict-Transport-Security"] = "max-age=31536000"
            await send(message)
        await self.app(scope, receive, send_with)


PORT = 8900


def allowed_hosts(port: int, dev: bool) -> tuple[str, ...]:
    """Exactly the names the console answers to on the port it listens on: no wildcard, no other names."""
    names = ("console.localhost", "127.0.0.1", "localhost") if dev else ("console.localhost",)
    return tuple(f"{n}:{port}" for n in names)


_PUBLIC_ORIGIN = re.compile(r"https://([a-z.]+):([1-9][0-9]{0,4})")


def public_hosts(raw: str) -> tuple[str, ...]:
    """CONSOLE_PUBLIC_ORIGINS, the TLS front door's addresses: a comma list of exact https://name:port, each name one the console
    certificate carries. Returns them as Host values (a browser leaves :443 out). Anything else raises ValueError."""
    out = []
    for item in raw.split(",") if raw else ():
        m = _PUBLIC_ORIGIN.fullmatch(item)
        if not m or m[1] not in IDENTITIES["console"].dns or int(m[2]) > 65535:
            raise ValueError(f"CONSOLE_PUBLIC_ORIGINS: not https://name:port with a name from the console certificate: {item!r}")
        out.append(m[1] if m[2] == "443" else f"{m[1]}:{m[2]}")
    return tuple(out)


class HostCheck:
    """ASGI middleware: any Host that is not exactly an allowed one gets 403 (blocks DNS rebinding)."""

    def __init__(self, app, hosts):
        self.app, self.hosts = app, frozenset(hosts)

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and dict(scope["headers"]).get(b"host", b"").decode("latin-1") not in self.hosts:
            e = errors.error_response(403, "host_not_allowed", "This address is not served here.")
            return await e(scope, receive, send)
        await self.app(scope, receive, send)


class _Limit(BodyLimit):
    @staticmethod
    async def _too_large(scope, receive, send):
        await errors.default_error(413)(scope, receive, send)


def _static_file(web_dir: Path | None, rel: str) -> Path | None:
    """A regular file inside web_dir, or None. Resolving first makes .., absolute paths and symlinks land outside."""
    if web_dir is None:
        return None
    root = web_dir.resolve()
    try:
        target = (root / rel.lstrip("/")).resolve()
    except (OSError, ValueError):
        return None
    return target if target.is_relative_to(root) and target.is_file() else None


async def _export_timer(app) -> None:
    while True:
        await asyncio.sleep(app.state.tools_every)
        try:
            await asyncio.to_thread(app.state.tools_publish)
        except Exception as e:  # one failed write must not stop the timer: a stale export hides every tool from the worker
            warn_limited("tools export timer", e)


def create_app(*, web_dir: Path | None = None, routers: Sequence[APIRouter] = (), max_body: int = MAX_BODY,
               data_dir: Path | None = None, clock=time.time, insecure_loopback_cookies: bool = False,
               audit: AuditWriter | None = None, second_factor: SecondFactor | None = None,
               flows: FlowsConfig | None = None, calls: CallsConfig | None = None, port: int = PORT,
               bootstrap_file: str | Path | None = None, studio=None,
               tools: tools_api.ToolsConfig | None = None, retrieval: retrieval_api.RetrievalConfig | None = None,
               answers: answers_api.AnswersConfig | None = None, documents: documents_api.DocumentsConfig | None = None,
               sim: sim_api.SimConfig | None = None, transcribe: transcribe_api.TranscribeConfig | None = None,
               public_origins: str = "") -> FastAPI:
    """data_dir holds users, sessions and the audit file; without it the staff routes are not mounted.
    flows (the flow and prompt roots and the publish_event, adopt and reload seams) mounts the catalogue, flow and line routes.
    insecure_loopback_cookies drops the cookie's Secure flag: only for HTTP on a loopback address.
    public_origins (see public_hosts) adds https names to the Host and Origin lists; it changes nothing else."""
    @asynccontextmanager
    async def lifespan(app):
        hub = getattr(app.state, "hub", None)
        if hub is not None:
            hub.start()
        beat = asyncio.create_task(_export_timer(app)) if getattr(app.state, "tools_publish", None) else None
        ctx = getattr(app.state, "ctx", None)
        drain = asyncio.create_task(documents_sync.drain_forever(documents.client, ctx.audit, documents.drain)) if documents and documents.client and ctx else None   # sync outcomes that land after the request
        try:
            yield
        finally:
            if beat:
                beat.cancel()
            if drain:
                drain.cancel()
            if hub is not None:
                await hub.stop()  # also closes the call-state client
            held = [getattr(cfg, a, None) for cfg, a in ((answers, "client"), (answers, "writer"), (documents, "client"), (sim, "client"),
                                                         (transcribe, "client"), (tools, "mcp"))] + [studio]
            await asyncio.gather(*[c.aclose() for c in held if hasattr(c, "aclose")], return_exceptions=True)  # noqa: BLE001 closing is best effort, one failed close must not stop the rest

    app = FastAPI(title="Synapse console", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    errors.install(app, secure)
    hosts = allowed_hosts(port, insecure_loopback_cookies)
    public = public_hosts(public_origins)
    app.add_middleware(_Limit, limit=max_body, overrides={("POST", "/api/documents"): max(max_body, documents_models.MAX_BODY),
                                                     ("POST", transcribe_api.PATH): max(max_body, transcribe_api.MAX_BODY)})
    app.add_middleware(HostCheck, hosts=hosts + public)
    app.add_middleware(SecurityHeaders, hsts=not insecure_loopback_cookies)  # added last, so outermost: it also covers the 413

    @app.get("/api/health")
    def health():
        return {"ok": True, "dev_banner": insecure_loopback_cookies}

    if data_dir is not None:
        db = init(data_dir)
        if documents:
            documents.drain.attach(Path(data_dir) / "documents-sync-anchor.json")
        app.state.ctx = Ctx(Users(db), Sessions(db, clock), Throttle(db, clock),
                            audit or JsonlAudit(Path(data_dir) / "audit.jsonl", clock),
                            second_factor or NoSecondFactor(), secure_cookie=not insecure_loopback_cookies,
                            limiter=RateLimit(clock), bootstrap_file=str(bootstrap_file) if bootstrap_file else None,
                            origins=frozenset([("http://" if insecure_loopback_cookies else "https://") + h for h in hosts]
                                              + ["https://" + h for h in public]))
        app.include_router(build_router())
        app.include_router(users_api.build_router())
        app.include_router(users_api.build_teams_router())
        app.include_router(names.build_router())
        bootstrap.run(app.state.ctx)
        calls = calls or CallsConfig(client=None)
        hub = app.state.hub = make_hub(calls)
        if flows is not None:
            sink = flows.publish_event
            flows = dataclasses.replace(flows, publish_event=lambda kind, payload: (sink(kind, payload), hub.publish(kind, payload)))
            if flows.adopt is _adopt_refused and calls.client is not None:
                flows.adopt = adopt.make_adopter(calls.client, hub, flows)
            app.include_router(build_flows_router(flows))
        tools = tools or tools_api.ToolsConfig()
        tools_router = tools_api.build_router(tools, db, clock, calls.client)
        app.include_router(tools_router)
        retrieval = retrieval or retrieval_api.RetrievalConfig()
        app.include_router(retrieval_api.build_router(retrieval))
        if tools.export:
            tools_router.publish()
            app.state.tools_publish = tools_router.publish
            app.state.tools_every = tools.export_every
        watcher = Watcher(calls, hub, db)
        app.include_router(build_calls_router(calls, hub, watcher, tools))
        app.include_router(explain_api.build_router(calls, watcher, tools, db,
                                                    flows.prompts_root if flows is not None else PROMPTS_ROOT))
        app.include_router(agent_api.build_router(calls))
        app.include_router(reviews_api.build_router(calls, db, clock))
        app.include_router(prompts_api.build_router(flows.prompts_root if flows is not None else PROMPTS_ROOT, calls, db, clock))
        app.include_router(answers_api.build_router(answers or answers_api.AnswersConfig()))
        app.include_router(documents_api.build_router(documents or documents_api.DocumentsConfig()))
        reader = performance.Reader(calls, tools, db)
        app.include_router(monitor_api.build_router(calls, TargetAlerts(calls.client, reader), WorkerAlerts(tools)))
        app.include_router(adopt.build_router(calls))
        app.include_router(cost_api.build_router())
        app.include_router(health_api.build_router(tools, calls))
        app.include_router(erasure_api.build_router(calls))
        app.include_router(customers_api.build_router(calls))
        app.include_router(audit_api.build_router(tools, calls))
        app.include_router(demo_api.build_router(calls))
        app.include_router(sim_api.build_router(sim or sim_api.SimConfig(client=None)))
        app.include_router(studio_api.build_router(studio))
        lifecycle = studio_api.build_lifecycle_router(studio, clock, flows.root if flows is not None else FlowsConfig.root, reader)
        app.include_router(lifecycle)
        if flows is not None and flows.catalogue is None:
            flows.catalogue = lifecycle.flow_catalogue
        if retrieval.catalogue is None:
            retrieval.catalogue = lifecycle.flow_catalogue
        app.include_router(transcribe_api.build_router(transcribe or transcribe_api.TranscribeConfig()))
    for r in routers:
        app.include_router(r)

    @app.api_route("/{path:path}", methods=["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE"], include_in_schema=False)
    def fallback(path: str, request: Request):
        if _is_api("/" + path):
            raise ApiError(404, "not_found", "Nothing was found here.")
        if request.method not in ("GET", "HEAD"):
            return errors.default_error(405)
        index = _static_file(web_dir, "index.html")
        if index is None:
            return HTMLResponse(UNBUILT, status_code=503)
        file = _static_file(web_dir, path)
        if file is not None and file != index:
            immutable = file.relative_to(web_dir.resolve()).parts[0] == "assets"
            cache = "public, max-age=31536000, immutable" if immutable else "no-cache"
            return FileResponse(file, headers={"Cache-Control": cache})
        if LIVEKIT_WS != DEFAULT_LIVEKIT_WS:  # the built page's meta policy names the default URL; keep it equal to the header
            page = _META_LIVEKIT.sub(lambda m: m.group(1) + LIVEKIT_WS, index.read_text("utf-8"))
            return HTMLResponse(page, headers={"Cache-Control": "no-cache"})
        return FileResponse(index, headers={"Cache-Control": "no-cache"})

    return app
