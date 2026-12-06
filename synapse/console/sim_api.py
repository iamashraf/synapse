"""/api/sim: the staff simulator's way to call-state's PUBLIC caller routes. Typed fixed paths, no generic proxy.

Staff are not callers: the console's own call-state client (X-Staff-Token, mutual TLS, internal listener) cannot call these routes.
The second client here reaches the public listener as a browser does (trusts the CA, presents no certificate) and sends the
console's own origin, which call-state must list in CALL_ALLOWED_ORIGINS. The keypad token is held by the staff browser and
forwarded per request; it and the JWT are never logged. Upstream text never travels on (status map and _scrub, as the customer gateway).
"""
import asyncio
import hashlib
import json
import logging
import re
import time
from dataclasses import dataclass, field
from typing import Literal

import httpx
from fastapi import APIRouter, Depends, Header, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field

from .auth import Subject, audit_off, require, signed_in
from .errors import ApiError
from .throttle import RateLimit
from synapse.ids import HEX32 as CALL_ID

log = logging.getLogger("synapse.console")
TOKEN = re.compile(r"[A-Za-z0-9_-]{16,128}")
MAX_BODY = 16384
SECRET_KEYS = frozenset({"keypad_token", "worker_token", "token"})
# call-state status -> (status, code, words); upstream text never travels on
MAPPED = {400: (400, "bad_request", "The request is not valid."), 401: (410, "expired", "The call is no longer open."),
          403: (410, "expired", "The call is no longer open."), 404: (503, "dependency_down", "The call service is not available."),
          405: (503, "dependency_down", "The call service is not available."), 409: (409, "conflict", "The call is not in a state that allows this."),
          413: (413, "body_too_large", "The request body is too large."), 422: (422, "invalid_request", "The call service refused this."),
          429: (429, "rate_limited", "Too many requests. Try again in a minute.")}


@dataclass
class SimConfig:
    client: httpx.AsyncClient | None  # base URL = call-state's public listener; read timeout None (the event stream is long-lived)
    origin: str = ""                  # the console's own origin, as call-state's CALL_ALLOWED_ORIGINS lists it
    create_per_min: int = 5           # per staff user
    max_live: int = 3                 # open sim calls per staff user
    max_streams: int = 2              # per staff session
    live_seconds: float = 1800.0      # a call's cap; a forgotten one stops counting after this
    clock: object = time.time
    customers: frozenset = frozenset()  # CONSOLE_SIM_CUSTOMERS: the demo customer ids a verify may name; empty refuses every id
    live: dict = field(default_factory=dict)  # staff user id -> open call id -> when it started (the calls a user may touch)


class Body(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class CreateBody(Body):
    line: str = Field(max_length=24, pattern=r"^[a-z][a-z0-9_]{0,23}$")
    channel: Literal["voice", "chat"]


class MessageBody(Body):
    text: str = Field(min_length=1, max_length=4000)


class KeypadBody(Body):
    customer_id: str = Field(max_length=64)
    pin: str = Field(max_length=64)
    card_last4: str = Field(max_length=16)


class VerifyStartBody(Body):
    customer_id: str = Field(pattern=r"^C[0-9]{4}$")
    dob: str = Field(pattern=r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")


class VerifyCodeBody(Body):
    code: str = Field(pattern=r"^[0-9]{6}$")


def _scrub(v):
    if isinstance(v, dict):
        return {k: _scrub(x) for k, x in v.items() if k not in SECRET_KEYS}
    return [_scrub(x) for x in v] if isinstance(v, list) else v


def _refused(r: httpx.Response, create: bool = False) -> ApiError:
    status, code, words = MAPPED.get(r.status_code, (503, "dependency_down", "The call service is not available."))
    if create and r.status_code in (401, 403):  # a refused create is the console's own setup (origin list), not a closed call
        status, code, words = 503, "dependency_down", "The call service is not available."
    retry = r.headers.get("retry-after", "")
    return ApiError(status, code, words, headers={"Retry-After": retry} if status == 429 and retry.isdigit() else None)


def _down() -> ApiError:
    return ApiError(503, "dependency_down", "The call service is not available.")


def build_router(sim: SimConfig) -> APIRouter:
    logging.getLogger("httpx").setLevel(logging.WARNING)  # its INFO lines carry the upstream path (the call id)
    r = APIRouter(prefix="/api/sim")
    creates = RateLimit(sim.clock, limit=sim.create_per_min, window=60)
    live, pending = sim.live, {}  # pending: creates past the cap check but not yet answered, so concurrent creates cannot overshoot
    streams: dict[str, int] = {}            # staff session id -> open streams

    def upstream() -> httpx.AsyncClient:
        if sim.client is None:
            raise ApiError(503, "dependency_down", "The call service is not configured.")
        return sim.client

    def ids(call_id: str, token: str, uid: int | None = None) -> dict:
        if not CALL_ID.fullmatch(call_id) or not TOKEN.fullmatch(token):
            raise ApiError(400, "bad_request", "The request is not valid.")
        if uid is not None and call_id not in count(uid):  # only the staff user who opened a call may touch it (in memory: a restart forgets)
            raise ApiError(410, "expired", "The call is no longer open.")
        return {"X-Keypad-Token": token, "Origin": sim.origin}

    async def send(method: str, path: str, headers: dict, body: dict | None = None) -> httpx.Response:
        try:
            return await upstream().request(method, path, json=body, headers=headers, timeout=httpx.Timeout(10.0, connect=2.0))
        except httpx.HTTPError:
            raise _down() from None

    def data_of(resp: httpx.Response) -> dict:
        try:
            d = resp.json()
        except ValueError:
            raise _down() from None
        if not isinstance(d, dict):
            raise _down()
        return d

    async def small(request: Request) -> None:
        declared = request.headers.get("content-length", "0")
        if declared.isdigit() and int(declared) > MAX_BODY:
            raise ApiError(413, "body_too_large", "The request body is too large.")

    def leg(d: dict) -> dict:  # the one place a room token leaves: the browser joins LiveKit with it
        lk = d.get("livekit") if isinstance(d.get("livekit"), dict) else {}
        out = {k: d[k] for k in ("room", "token") if isinstance(d.get(k), str)}
        if isinstance(lk.get("ws_url"), str):
            out["livekit"] = {"ws_url": lk["ws_url"]}
        return out

    def allowed_customer(cid: str) -> None:  # the same refusal for an unknown id and an unlisted one: no oracle
        if cid not in sim.customers:
            raise ApiError(400, "bad_request", "The request is not valid.")

    def count(uid: int) -> dict[str, float]:
        now = sim.clock()
        mine = live.setdefault(uid, {})
        for k in [k for k, t in mine.items() if now - t > sim.live_seconds]:
            del mine[k]
        return mine

    @r.post("/calls", dependencies=[Depends(small)])
    async def create(body: CreateBody, request: Request, who: Subject = Depends(require("sim.run"))):
        ctx = request.app.state.ctx
        mine = count(who.user.id)
        if len(mine) + pending.get(who.user.id, 0) >= sim.max_live or not creates.allow(str(who.user.id)):
            await audit_off(ctx, who.user.id, "sim.create", request.url.path, "denied", "rate_limit")
            raise ApiError(429, "rate_limited", "Too many simulator calls. Try again in a minute.", headers={"Retry-After": "60"})
        pending[who.user.id] = pending.get(who.user.id, 0) + 1  # the slot is held across the await
        try:
            resp = await send("POST", "/calls", {"Origin": sim.origin}, {"line": body.line, "channel": body.channel, "test": True})
            if resp.status_code != 200:
                raise _refused(resp, create=True)
            d = data_of(resp)
        finally:
            pending[who.user.id] -= 1
        if not isinstance(d.get("call_id"), str) or not CALL_ID.fullmatch(d["call_id"]) or not isinstance(d.get("keypad_token"), str):
            raise _down()
        try:
            await audit_off(ctx, who.user.id, "sim.create", f"line:{body.line}:{body.channel}", "allowed", "ok", call_id=d["call_id"])
        except ApiError:  # no row, no call: close the one just opened
            await send("POST", f"/calls/{d['call_id']}/end", ids(d["call_id"], d["keypad_token"]) if TOKEN.fullmatch(d["keypad_token"]) else {"Origin": sim.origin})
            raise
        mine[d["call_id"]] = sim.clock()
        log.info(json.dumps({"event": "sim_create", "ref": hashlib.sha256(d["call_id"].encode()).hexdigest()[:8]}))
        return {"call_id": d["call_id"], "keypad_token": d["keypad_token"], **leg(d)}

    async def post(call_id: str, token: str, up: str, body: BaseModel | None, who: Subject) -> dict:
        h = ids(call_id, token, who.user.id)
        resp = await send("POST", f"/calls/{call_id}/{up}", h, body.model_dump() if body else None)
        if resp.status_code != 200:
            raise _refused(resp)
        return _scrub(data_of(resp))

    @r.post("/calls/{call_id}/messages", dependencies=[Depends(small)])
    async def messages(call_id: str, body: MessageBody, request: Request, who: Subject = Depends(require("sim.run")),
                       x_keypad_token: str = Header("")):
        return await post(call_id, x_keypad_token, "messages", body, who)

    @r.post("/calls/{call_id}/verify", dependencies=[Depends(small)])
    async def verify(call_id: str, body: KeypadBody, request: Request, who: Subject = Depends(require("sim.run")),
                     x_keypad_token: str = Header("")):  # voice calls: the keypad route (409 until the caller has joined the room)
        allowed_customer(body.customer_id)
        return await post(call_id, x_keypad_token, "verify", body, who)

    @r.post("/calls/{call_id}/verify/start", dependencies=[Depends(small)])
    async def verify_start(call_id: str, body: VerifyStartBody, request: Request, who: Subject = Depends(require("sim.run")),
                           x_keypad_token: str = Header("")):  # chat calls: what the caller page uses
        allowed_customer(body.customer_id)
        return await post(call_id, x_keypad_token, "caller/chat/verify/start", body, who)

    @r.post("/calls/{call_id}/verify/code", dependencies=[Depends(small)])
    async def verify_code(call_id: str, body: VerifyCodeBody, request: Request, who: Subject = Depends(require("sim.run")),
                          x_keypad_token: str = Header("")):
        return await post(call_id, x_keypad_token, "caller/chat/verify/code", body, who)

    @r.post("/calls/{call_id}/end", dependencies=[Depends(small)])
    async def end(call_id: str, request: Request, who: Subject = Depends(require("sim.run")), x_keypad_token: str = Header("")):
        out = await post(call_id, x_keypad_token, "end", None, who)
        live.get(who.user.id, {}).pop(call_id, None)  # only after call-state ended it: a failed end leaves the call open and counted
        return out

    @r.post("/calls/{call_id}/voice-leg", dependencies=[Depends(small)])
    async def voice_leg(call_id: str, request: Request, who: Subject = Depends(require("sim.run")), x_keypad_token: str = Header("")):
        h = ids(call_id, x_keypad_token, who.user.id)
        resp = await send("POST", f"/calls/{call_id}/voice-leg", h)
        if resp.status_code != 200:
            raise _refused(resp)
        out = leg(data_of(resp))
        if "token" not in out:
            raise _down()
        await audit_off(request.app.state.ctx, who.user.id, "sim.create", "voice-leg", "allowed", "ok", call_id=call_id)
        return out

    @r.get("/calls/{call_id}/stream", response_class=StreamingResponse,
           responses={200: {"description": "Server-sent events", "content": {"text/event-stream": {"schema": {"type": "string"}}}}})
    async def stream(call_id: str, request: Request, who: Subject = Depends(require("sim.run")), x_keypad_token: str = Header("")):
        ctx = request.app.state.ctx
        h = ids(call_id, x_keypad_token, who.user.id)
        if streams.get(who.sid, 0) >= sim.max_streams:
            raise ApiError(429, "rate_limited", "Too many streams are open.", headers={"Retry-After": "5"})
        streams[who.sid] = streams.get(who.sid, 0) + 1  # reserved before the await, so concurrent opens cannot overshoot
        open_, up = [True], None

        async def release():  # once: from the body, from the response ending, or from a failed open
            if open_[0]:
                open_[0] = False
                streams[who.sid] -= 1
                if not streams[who.sid]:
                    del streams[who.sid]
                if up is not None:
                    await up.aclose()

        last = request.headers.get("last-event-id", "")
        if last.isdigit() and len(last) <= 19:
            h["Last-Event-ID"] = last
        try:
            up = await upstream().send(upstream().build_request("GET", f"/calls/{call_id}/chat/stream", headers=h), stream=True)
        except BaseException as e:  # a cancelled open gives its slot back too
            await release()
            if isinstance(e, httpx.HTTPError):
                raise _down() from None
            raise
        if up.status_code != 200:
            await release()
            raise _refused(up)

        async def gen():
            try:
                async for chunk in up.aiter_raw():
                    if not await asyncio.to_thread(signed_in, ctx, who):  # shortcut: checked per chunk, so a silent stream outlives sign-out until its next frame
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

    return r
