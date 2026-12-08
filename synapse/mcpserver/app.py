"""The MCP server: the only way an agent reaches the demo apps. It holds no state of its own: call-state decides every tool
call (tool-check) and hands back the pinned tool body, so the server runs exactly what the call pinned. Per call it checks
the arguments, rate-limits, runs the one named app operation and returns only the declared result fields. Every call ends
in one tool event to call-state, with no argument or result values. Tools come from the pin, so there is no tools/list."""
import asyncio
import logging
import re
import time
from collections import deque
from contextlib import asynccontextmanager
from urllib.parse import quote

import httpx
from mcp.server.lowlevel import Server
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from pydantic import ValidationError
from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.routing import Mount, Route

from synapse.studio.blocks.tool import HttpSpec, check_args

log = logging.getLogger(__name__)
CALL_HEADER = "x-synapse-call"
CALL_ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
TOOL = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
ITEMS_MAX = 10
PER_CALL_TOOL = (5, 10.0)  # calls per window (s), per call and tool
PER_APP = (50, 1.0)  # calls per window (s), per app, across all calls


class RateLimit:
    """A sliding window per key, in memory: one replica."""

    def __init__(self, n: int, window: float, clock=time.monotonic):
        self.n, self.window, self.clock, self.seen = n, window, clock, {}

    def allow(self, key) -> bool:
        now = self.clock()
        if len(self.seen) > 10_000:  # ended calls' keys: drop the idle ones
            self.seen = {k: q for k, q in self.seen.items() if q and now - q[-1] < self.window}
        q = self.seen.setdefault(key, deque())
        while q and now - q[0] >= self.window:
            q.popleft()
        if len(q) >= self.n:
            return False
        q.append(now)
        return True


def shape(spec: HttpSpec, data) -> dict:
    """Only the declared fields, typed and capped; anything else is dropped. ValueError for a reply of the wrong shape."""
    def one(d) -> dict:
        if not isinstance(d, dict):
            raise ValueError("record")
        out = {}
        for f in spec.result:
            v = d.get(f.name)
            if f.type == "string" and isinstance(v, str):
                out[f.name] = v[:f.max_length]
            elif (f.type == "integer" and type(v) is int) or (f.type == "boolean" and isinstance(v, bool)):
                out[f.name] = v
        return out
    if spec.items is None:
        return one(data)
    rows = data.get(spec.items) if isinstance(data, dict) else None
    if not isinstance(rows, list):
        raise ValueError("items")
    return {spec.items: [one(r) for r in rows[:ITEMS_MAX]]}


def fill(path: str, customer: str | None, args: dict) -> str:
    return re.sub(r"\{([a-z_]+)\}", lambda m: quote(str(customer if m[1] == "customer_id" else args[m[1]]), safe=""), path)


class Runner:
    def __init__(self, callstate: httpx.AsyncClient, apps: dict[str, str], app_http: httpx.AsyncClient, clock=time.monotonic):
        self.callstate, self.apps, self.app_http, self.clock = callstate, apps, app_http, clock
        self.per_call, self.per_app = RateLimit(*PER_CALL_TOOL, clock), RateLimit(*PER_APP, clock)
        self.events: set[asyncio.Task] = set()

    async def call(self, call_id: str, tool: str, arguments: dict) -> dict:
        """{"ok": True, "result": ...} or {"ok": False, "outcome": code, ...}. Never raises."""
        t0, version = self.clock(), arguments.get("version") if isinstance(arguments, dict) else None
        out = {"ok": False, "outcome": "failed"}
        try:
            out = await self._run(call_id, tool, arguments)
        except Exception as e:  # a fault here is a failed call, never a dropped one
            log.warning("tool %s failed: %s", tool, type(e).__name__)
        finally:
            if isinstance(version, str) and re.fullmatch(r"[a-z0-9]{1,16}", version):
                self._event(call_id, tool, version, "ok" if out["ok"] else out["outcome"], self.clock() - t0)
        return out

    async def _run(self, call_id: str, tool: str, arguments) -> dict:
        version, args, pending = (arguments.get(k) for k in ("version", "args", "pending")) if isinstance(arguments, dict) else (None,) * 3
        if not (isinstance(version, str) and isinstance(args, dict) and isinstance(pending, str | None)):
            return {"ok": False, "outcome": "bad_params"}
        if not self.per_call.allow((call_id, tool)):
            return {"ok": False, "outcome": "rate_limited"}
        # asked once per tool call: the cap is counted here, so the read retry below never asks again
        try:
            r = await self.callstate.get(f"/calls/{call_id}/tool-check", params={"tool": tool, "version": version, "pending": pending or ""})
        except httpx.HTTPError:
            return {"ok": False, "outcome": "unavailable"}
        if r.status_code == 403:
            return {"ok": False, "outcome": "refused", "reason": str(r.json().get("detail", ""))[:64]}
        if r.status_code != 200:
            return {"ok": False, "outcome": "unavailable"}
        grant = r.json()
        try:
            spec = HttpSpec.model_validate(grant["spec"])
        except (KeyError, ValidationError):
            return {"ok": False, "outcome": "failed"}
        write = spec.method != "GET"
        # a write runs the arguments the caller confirmed, as call-state holds them; the model's are not used
        if (args := check_args(spec, grant.get("pending") if write else args)) is None:
            return {"ok": False, "outcome": "bad_params"}
        if not self.per_app.allow(spec.app):
            return {"ok": False, "outcome": "rate_limited"}
        in_path = set(re.findall(r"\{([a-z_]+)\}", spec.path))
        url = self.apps[spec.app] + fill(spec.path, grant.get("customer"), args)
        rest = {k: v for k, v in args.items() if k not in in_path}  # a write's body, a read's query
        for attempt in range(1 if write else 2):  # a read retries once; a write never does
            last = attempt == (0 if write else 1)
            try:
                resp = await self.app_http.request(spec.method, url, json=rest if write else None,
                                                   params=None if write else rest, timeout=spec.timeout)
            except httpx.ConnectError:  # nothing was sent
                if last:
                    return {"ok": False, "outcome": "unavailable"}
                continue
            except httpx.HTTPError:  # sent: a write may have run
                if last:
                    return {"ok": False, "outcome": "unknown" if write else "unavailable"}
                continue
            if resp.status_code >= 500:
                if last:
                    return {"ok": False, "outcome": "unknown" if write else "unavailable"}
                continue
            if resp.status_code >= 400:  # the app's answer: no such record, already delivered
                return {"ok": False, "outcome": "failed", "status": resp.status_code}
            try:
                return {"ok": True, "result": shape(spec, resp.json())}
            except ValueError:
                return {"ok": False, "outcome": "unknown" if write else "failed"}
        return {"ok": False, "outcome": "unavailable"}

    def _event(self, call_id: str, tool: str, version: str, outcome: str, seconds: float) -> None:
        """In the background: the reply never waits on the call story. A lost event is logged."""
        async def post():
            try:
                r = await self.callstate.post(f"/calls/{call_id}/tool-event", json={
                    "tool": tool, "version": version, "outcome": outcome, "latency_ms": int(seconds * 1000)}, timeout=2.0)
                if r.status_code != 204:
                    log.warning("tool event refused: %s", r.status_code)
            except Exception as e:
                log.warning("tool event lost: %s", type(e).__name__)
        t = asyncio.ensure_future(post())
        self.events.add(t)
        t.add_done_callback(self.events.discard)


def create_app(runner: Runner) -> Starlette:
    server = Server("synapse-mcp")

    @server.call_tool(validate_input=False)  # checked against the pinned body, which only call-state hands out
    async def call_tool(name: str, arguments: dict) -> dict:
        request = server.request_context.request
        call_id = request.headers.get(CALL_HEADER, "") if request is not None else ""
        if not (CALL_ID.fullmatch(call_id) and TOOL.fullmatch(name)):
            return {"ok": False, "outcome": "bad_params"}
        return await runner.call(call_id, name, arguments)

    manager = StreamableHTTPSessionManager(app=server, stateless=True, json_response=True)

    @asynccontextmanager
    async def lifespan(app):
        async with manager.run():
            yield
        if runner.events:  # the last tool events reach call-state; each one logs its own failure
            await asyncio.wait(runner.events, timeout=3)

    async def healthz(request):
        return JSONResponse({"ok": True})

    app = Starlette(routes=[Route("/healthz", healthz, methods=["GET"]), Mount("/mcp", app=manager.handle_request)], lifespan=lifespan)
    return app
