"""The customer gateway app. See __init__ for the contract and routes_table for the allow-list."""
import hashlib
import json
import logging
import os
import re
import time
from pathlib import Path

import httpx
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response, StreamingResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from synapse.guard import mask_display
from synapse.guard.email import mask_email
from .routes_table import LINES, OWN, PROXIED
from .session import MAX_STREAMS, Session, Sessions

DIALED = re.compile(r"\+[1-9][0-9]{6,14}")  # E.164-shaped, as call-state's to_number

log = logging.getLogger("synapse.customer")
COOKIE, COOKIE_LOOPBACK = "__Host-syn_cust", "syn_cust"
CSRF_HEADER = "x-synapse-customer"
MAX_BODY = 4096
VOICE_PATH, MAX_VOICE_BODY = "/customer/chat/voice", 350_000  # one spoken answer: 8 s of 16 kHz PCM16 as base64 (call-state caps it too)
# the console's policy, with its own origin: no staff origin appears here (tests pin that)
_TRUSTED_TYPES = "; require-trusted-types-for 'script'; trusted-types 'none'"
# LIVEKIT_WS_URL (the value call-state hands the browser) is ws on the base stack and wss on the mtls overlay; anything but a bare ws/wss origin falls back to ws
_DEFAULT_WS = "ws://call.localhost:9980"
_LIVEKIT_WS = re.compile(r"wss?://[a-z0-9][a-z0-9.-]*(:[0-9]{1,5})?")
_ws = os.environ.get("LIVEKIT_WS_URL", "")
LIVEKIT_WS = _ws if _LIVEKIT_WS.fullmatch(_ws) else _DEFAULT_WS
_STRICT = ("default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; font-src 'self'; "
           f"connect-src 'self' {LIVEKIT_WS}; media-src 'self' blob:; worker-src 'none'; frame-src 'none'; "
           "frame-ancestors 'none'; form-action 'self'; base-uri 'none'; object-src 'none'")


def csp_for(mode: str | None) -> str:
    """Strict unless the mode is exactly "relaxed" (CUSTOMER_CSP_MODE; anything else fails closed to strict).
    Relaxed drops only the two trusted-types directives, a demo fallback if they break the page in a real browser."""
    return _STRICT if mode == "relaxed" else _STRICT + _TRUSTED_TYPES


CSP = csp_for(os.environ.get("CUSTOMER_CSP_MODE"))
HEADERS = {"Content-Security-Policy": CSP, "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer",
           "Cross-Origin-Opener-Policy": "same-origin", "Cross-Origin-Resource-Policy": "same-origin",
           "Permissions-Policy": "microphone=(self), camera=(), geolocation=()"}
# call-state status -> (status, code) for the browser; upstream text never travels on
MAPPED = {400: (400, "bad_request"), 401: (410, "expired"), 403: (410, "expired"), 404: (503, "unavailable"),
          405: (503, "unavailable"), 409: (409, "conflict"), 413: (413, "too_long"), 422: (422, "refused"), 429: (429, "rate")}
# the PIN pad alone: (status, call-state detail) -> answer. Call-state answers a wrong PIN, an unknown id and a locked account alike; they keep the session
KEYPAD = {(401, "verification failed"): (422, "wrong_pin")}
# starting a session: call-state's per-peer live-call cap (ADR 0097) has its own line; every other 429 stays "rate"
START = {(429, "too many live calls"): (429, "too_many_calls")}
SECRET_KEYS = frozenset({"keypad_token", "worker_token"})


class Fail(Exception):
    def __init__(self, status: int, code: str, headers: dict | None = None):
        self.status, self.code, self.headers = status, code, headers or {}


def _fail_from(r: httpx.Response, details: dict | None = None) -> Fail:
    """details: (status, call-state detail) -> answer, for the routes whose refusals the page words apart (KEYPAD, START)."""
    status, code = MAPPED.get(r.status_code, (503, "unavailable"))
    if details:
        try:
            detail = r.json().get("detail")
        except (ValueError, AttributeError):
            detail = None
        status, code = details.get((r.status_code, detail), (status, code))
    retry = r.headers.get("retry-after", "")
    return Fail(status, code, {"Retry-After": retry} if status == 429 and retry.isdigit() else None)


def _scrub(v):
    if isinstance(v, dict):
        return {k: _scrub(x) for k, x in v.items() if k not in SECRET_KEYS}
    return [_scrub(x) for x in v] if isinstance(v, list) else v


def _static(web_dir: Path, path: str) -> Path | None:
    root = web_dir.resolve()
    try:
        f = (root / path.lstrip("/")).resolve()
    except (OSError, ValueError):  # a NUL byte in the path: a 404, not a 500
        return None
    return f if f.is_file() and f.is_relative_to(root) else None


def create_app(*, upstream: httpx.AsyncClient, origin: str, web_dir: Path | None = None, clock=time.time,
               insecure_loopback_cookies: bool = False, demo_phone: bool = False,
               feedback_file: Path | None = None, peer_token: str | None = None) -> FastAPI:
    """upstream: a client whose base URL is call-state. origin: this page's exact origin (what call-state allows and every POST must carry).
    peer_token: the secret shared with call-state; with it, POST /calls names the browser's address so call-state can cap per peer."""
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    sessions, cookie = Sessions(clock), COOKIE_LOOPBACK if insecure_loopback_cookies else COOKIE
    app.state.sessions = sessions  # for tests
    feedback: list[dict] = []

    def err(status: int, code: str, headers: dict | None = None) -> JSONResponse:
        return JSONResponse({"error": code}, status_code=status, headers=headers)

    @app.middleware("http")
    async def guard(request: Request, call_next):
        path = request.url.path
        try:
            if request.method == "POST":
                cap = MAX_VOICE_BODY if path == VOICE_PATH else MAX_BODY
                declared = request.headers.get("content-length", "0")
                if declared.isdigit() and int(declared) > cap:
                    raise Fail(413, "too_long")
                body = b""
                async for chunk in request.stream():  # stop reading at the cap: a chunked body has no length to trust
                    body += chunk
                    if len(body) > cap:
                        raise Fail(413, "too_long")
                request._body = body  # what request.body() would have cached for the handler
                if (request.headers.get("origin") != origin or request.headers.get(CSRF_HEADER) != "1"
                        or request.headers.get("content-type", "").split(";")[0].strip() != "application/json"):
                    raise Fail(403, "forbidden")
            resp = await call_next(request)
        except Fail as e:
            resp = err(e.status, e.code, e.headers)
        for k, v in HEADERS.items():
            resp.headers[k] = v
        if path.startswith("/customer/") or resp.status_code >= 400:
            resp.headers["Cache-Control"] = "no-store"
        log.info(json.dumps({"event": "req", "m": request.method, "path": path if path in {p for _, p in _ALL} else "other", "status": resp.status_code}))
        return resp

    _ALL = {*((m, p) for m, p, _, _ in PROXIED), *OWN}

    @app.exception_handler(Fail)
    async def _fail(_, e: Fail):
        return err(e.status, e.code, e.headers)

    @app.exception_handler(StarletteHTTPException)
    async def _http(_, e):
        return err(404, "not_found")  # also 405: a known path with the wrong method is not told apart

    @app.exception_handler(RequestValidationError)
    async def _invalid(_, e):
        return err(400, "bad_request")  # never the input echo

    def session_of(request: Request, ended_ok: bool = False) -> tuple[str | None, Session]:
        sid = request.cookies.get(cookie)
        s = sessions.get(sid)
        if s is None or (s.ended and not ended_ok):
            raise Fail(410, "expired")
        return sid, s

    async def up(method: str, path: str, s: Session, body: dict | None = None, token: str | None = None) -> httpx.Response:
        try:  # token= is for the one post-End route (transcript); every other route sends s.keypad, empty after End
            return await upstream.request(method, path, json=body, headers={"X-Keypad-Token": s.keypad if token is None else token})
        except httpx.HTTPError:
            raise Fail(503, "unavailable") from None

    async def body_of(request: Request) -> dict:
        try:
            b = await request.json()
        except ValueError:
            raise Fail(400, "bad_request") from None
        if not isinstance(b, dict):
            raise Fail(400, "bad_request")
        return b

    @app.get("/customer/lines")
    async def lines():
        return {"lines": [{"key": k, "label": v} for k, v in LINES.items()], "demo_phone": demo_phone}

    @app.post("/customer/session")
    async def start(request: Request):
        b = await body_of(request)
        line, channel, number = b.get("line"), b.get("channel"), b.get("to_number")
        if "to_number" in b:  # a dialed number instead of a line key; call-state resolves it
            if "line" in b or not isinstance(number, str) or not DIALED.fullmatch(number):
                raise Fail(400, "bad_request")
            line = "dialed"  # the page and the feedback row never hold the number
        elif line not in LINES:
            raise Fail(400, "bad_request")
        if channel not in ("call", "chat") or set(b) - {"line", "channel", "to_number"}:
            raise Fail(400, "bad_request")
        peer = request.client.host if request.client else "unknown"
        if not sessions.admit(peer):
            raise Fail(429, "rate", {"Retry-After": "60"})
        if (old := sessions.drop(request.cookies.get(cookie))) and not old.ended:
            await up("POST", f"/calls/{old.call_id}/end", old)  # a second call from one browser ends the first
        try:
            r = await upstream.post("/calls", json={("to_number" if number else "line"): number or line, "channel": "voice" if channel == "call" else "chat"},
                                    headers={"Origin": origin, **({"X-Synapse-Peer": peer, "X-Synapse-Peer-Token": peer_token} if peer_token else {})})
            data = r.json() if r.status_code == 200 else None
        except (httpx.HTTPError, ValueError):
            raise Fail(503, "unavailable") from None
        if r.status_code != 200:
            raise _fail_from(r, details=START)
        if not isinstance(data, dict) or not isinstance(data.get("call_id"), str) or not isinstance(data.get("keypad_token"), str):
            raise Fail(503, "unavailable")
        sid, s = sessions.create(call_id=data["call_id"], keypad=data["keypad_token"], channel=channel, line=line)
        resp = JSONResponse({"ref": hashlib.sha256(s.call_id.encode()).hexdigest()[:8], "channel": channel, "line": line})
        resp.set_cookie(cookie, sid, httponly=True, samesite="strict", path="/", secure=not insecure_loopback_cookies,
                        max_age=1800)
        return resp

    @app.post("/customer/call/token")
    async def call_token(request: Request):
        _, s = session_of(request)
        # chat to call: the same call record, a voice leg. A call: a fresh token on every join, so a rejoin after the
        # create token's life still works; nothing is cached here (ADR 0096)
        r = await up("POST", f"/calls/{s.call_id}/voice-leg" if s.channel == "chat" else f"/calls/{s.call_id}/token", s)
        if r.status_code == 404:  # call-state answers an unknown, ended or chat-only call alike: no voice token for this call
            if s.channel != "chat":  # the call is over (the agent ended it and the page's rejoin lands here): end it as /customer/end does, so the one feedback post works
                s.ended, s.fb_keypad, s.keypad = True, s.keypad, ""
            raise Fail(409, "conflict")
        if r.status_code != 200:
            raise _fail_from(r)
        try:
            d = r.json()
            return {"token": d["token"], "livekit_url": (d.get("livekit") or {}).get("ws_url")}
        except (ValueError, KeyError, AttributeError, TypeError):
            raise Fail(503, "unavailable") from None

    @app.get("/customer/events")
    async def events(request: Request):
        sid, s = session_of(request)
        if s.streams >= MAX_STREAMS:
            raise Fail(429, "rate")
        last = request.headers.get("last-event-id", "")
        headers = {"X-Keypad-Token": s.keypad, **({"Last-Event-ID": last} if last.isdigit() and len(last) <= 19 else {})}
        try:
            r = await upstream.send(upstream.build_request("GET", f"/calls/{s.call_id}/chat/stream", headers=headers), stream=True)
        except httpx.HTTPError:
            raise Fail(503, "unavailable") from None
        if r.status_code != 200:
            await r.aclose()
            raise _fail_from(r)
        s.streams += 1
        open_ = [True]

        async def release():  # once, from the body or from the response ending; a body that never started cannot release itself
            if open_[0]:
                open_[0] = False
                s.streams -= 1
                await r.aclose()

        async def gen():
            try:
                async for chunk in r.aiter_raw():
                    if sessions.get(sid, touch=False) is None:  # shortcut: checked per chunk, so a silent stream outlives expiry until its next frame
                        break
                    yield chunk
            finally:
                await release()

        class Counted(StreamingResponse):
            async def __call__(self, scope, receive, send):
                try:
                    await super().__call__(scope, receive, send)
                finally:
                    await release()

        return Counted(gen(), media_type="text/event-stream", headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})

    @app.post("/customer/end")
    async def end(request: Request):
        _, s = session_of(request)
        await up("POST", f"/calls/{s.call_id}/end", s)  # an upstream failure still ends the customer's session
        s.ended, s.fb_keypad, s.keypad = True, s.keypad, ""
        return {"state": "ended"}

    @app.post("/customer/feedback")
    async def send_feedback(request: Request):
        sid = request.cookies.get(cookie)
        s = sessions.get(sid)  # the session outlives the call's end for this one write
        b = await body_of(request)
        rating, comment = b.get("rating"), b.get("comment", "")
        if (s is None or not s.ended or s.fed or type(rating) is not int or not 1 <= rating <= 5
                or not isinstance(comment, str) or len(comment) > 500 or set(b) - {"rating", "comment"}):
            raise Fail(400 if s else 410, "bad_request" if s else "expired")
        s.fed = True
        try:  # call-state keeps the masked copy next to the call; the gateway's own file below stays as it was
            await upstream.post(f"/calls/{s.call_id}/feedback", json={"rating": rating, "comment": comment},
                                headers={"X-Keypad-Token": s.fb_keypad})
        except httpx.HTTPError:
            pass
        row = {"at": int(clock()), "line": s.line, "rating": rating, "comment": mask_display(mask_email(comment))}  # one masker; no call id
        feedback.append(row)
        if feedback_file:
            with feedback_file.open("a") as f:
                f.write(json.dumps(row) + "\n")
        return {"state": "thanks"}

    def proxy(method: str, upath: str, kind: str, gated: bool, p: str):
        async def handler(request: Request):
            if gated:
                raise Fail(404, "not_found")
            # the transcript download stays open after End on the kept token; call-state enforces the window (CALLER_ENDED_TOKEN_SECONDS)
            _, s = session_of(request, ended_ok=kind == "text")
            r = await up(method, upath.format(id=s.call_id), s, await body_of(request) if method == "POST" else None,
                         token=(s.keypad or s.fb_keypad) if kind == "text" else None)
            if r.status_code != 200:
                raise _fail_from(r, KEYPAD if p == "/customer/keypad" else None)
            if kind == "text":
                return Response(r.text, media_type="text/plain; charset=utf-8",
                                headers={"Content-Disposition": 'attachment; filename="synapse-bank-chat.txt"'})
            try:
                d = r.json()
            except ValueError:
                raise Fail(503, "unavailable") from None
            return _scrub(d) if isinstance(d, dict) else Response(status_code=503)
        return handler

    for m, p, u, k in PROXIED:
        app.add_api_route(p, proxy(m, u, k, p == "/customer/demo-phone" and not demo_phone, p), methods=[m])

    @app.api_route("/{path:path}", methods=["GET", "HEAD"], include_in_schema=False)
    async def static(path: str):
        if path.startswith("customer/") or web_dir is None:
            return err(404, "not_found")
        index = _static(web_dir, "index.html")
        if index is None:
            return err(503, "unavailable")
        f = _static(web_dir, path)
        if f is not None and f != index:
            return FileResponse(f, headers={"Cache-Control": "public, max-age=31536000, immutable" if path.startswith("assets/") else "no-cache"})
        if LIVEKIT_WS != _DEFAULT_WS:  # the built page's meta policy names the default URL; keep it equal to the header
            page = index.read_text("utf-8").replace(_DEFAULT_WS, LIVEKIT_WS)
            return HTMLResponse(page, headers={"Cache-Control": "no-store"})
        return FileResponse(index, headers={"Cache-Control": "no-store"})

    return app
