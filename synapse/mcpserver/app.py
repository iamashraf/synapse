"""The MCP server: the only way an agent reaches the demo apps, sql databases and third-party MCP servers. It holds no state of its own: call-state decides every tool
call (tool-check) and hands back the pinned tool body, so the server runs exactly what the call pinned. Per call it checks
the arguments, rate-limits, runs the one named app operation and returns only the declared result fields. Every call ends
in one tool event to call-state, with no argument or result values. Tools come from the pin, so there is no tools/list.
The bank tools' actions (catalogue.RELAYED) are relayed to call-state's own action routes, which still decide and run them."""
import asyncio
import logging
import re
import sqlite3
import time
from collections import deque
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from urllib.parse import quote, urlsplit

import httpx
from mcp.server.lowlevel import Server
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from pydantic import ValidationError
from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.routing import Mount, Route

from synapse.mcpserver.client import McpError, call_tool, list_tools
from synapse.studio.blocks.tool import HttpSpec, McpSpec, OpSpec, SqlSpec, SystemSpec, check_args
from synapse.studio.catalogue import RELAYED
from synapse.tracing import join_call, make_provider, trace_requests

log = logging.getLogger(__name__)
CALL_HEADER = "x-synapse-call"
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")  # keeps newline and tab
RETRY_DELAY_S = 0.2
CALL_ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
TOOL = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
ITEMS_MAX = 10
PER_CALL_TOOL = (5, 10.0)  # calls per window (s), per call and tool
PER_APP = (50, 1.0)  # calls per window (s), per app, across all calls
# a relayed bank action carries the worker's own credentials and claim to call-state, which checks them as before
FORWARD = ("authorization", "x-synapse-agent", "x-caller-sid", "x-synapse-cost", "x-synapse-model", "traceparent", "tracestate")
BODY_KEYS = {"card": 64, "txn": 64, "reason": 200}  # call-state's ActionBody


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


SPECS = {"http": HttpSpec, "sql": SqlSpec, "system": SystemSpec, "mcp": McpSpec}


def shape(spec: OpSpec, data) -> dict:
    """Only the declared fields, typed and capped; anything else is dropped. ValueError for a reply of the wrong shape."""
    def one(d) -> dict:
        if not isinstance(d, dict):
            raise ValueError("record")
        out = {}
        for f in spec.result:
            v = d.get(f.name)
            if f.type == "string" and isinstance(v, str):
                out[f.name] = _CONTROL.sub("", v)[:f.max_length]
            elif (f.type == "integer" and type(v) is int) or (f.type == "boolean" and isinstance(v, bool)):
                out[f.name] = v
        return out
    if spec.items is None:
        return one(data)
    rows = data.get(spec.items) if isinstance(data, dict) else None
    if not isinstance(rows, list):
        raise ValueError("items")
    return {spec.items: [one(r) for r in rows[:ITEMS_MAX]]}


def done(spec: OpSpec, data) -> dict:
    """The shaped answer. `_over` (never sent on) says a result field crossed its route_above: only call() reads it."""
    result = shape(spec, data)
    rows = spec.rows(result)
    over = any(f.route_above is not None and type(r.get(f.name)) is int and r[f.name] > f.route_above for f in spec.result for r in rows)
    return {"ok": True, "result": result, **({"_over": True} if over else {})}


_ALLOWED = frozenset({sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ, sqlite3.SQLITE_INSERT, sqlite3.SQLITE_UPDATE, sqlite3.SQLITE_DELETE,
                      sqlite3.SQLITE_FUNCTION, sqlite3.SQLITE_RECURSIVE, sqlite3.SQLITE_TRANSACTION})  # the last: the driver's own BEGIN and COMMIT


def _authorize(action, arg1, arg2, schema, source) -> int:
    """The owner's statement may read and change rows of the main schema, nothing else: no ATTACH, PRAGMA, VACUUM INTO, DDL."""
    return sqlite3.SQLITE_OK if action in _ALLOWED and schema in (None, "main", "temp") else sqlite3.SQLITE_DENY


def run_sql(path: str, spec: SqlSpec, args: dict, customer: str | None, write: bool) -> list[dict]:
    """The owner's one statement, values bound by name. A read opens the file read-only, so it can change nothing."""
    db = sqlite3.connect(f"file:{path}?mode={'rw' if write else 'ro'}", uri=True, timeout=spec.timeout)
    db.set_authorizer(_authorize)
    try:
        cur = db.execute(spec.query, {**args, **({"customer_id": customer} if spec.own else {})})
        cols = [c[0] for c in cur.description or ()]
        rows = [dict(zip(cols, r)) for r in cur.fetchmany(ITEMS_MAX)]
        db.commit()
        return rows
    finally:
        db.close()


def run_system(spec: SystemSpec) -> dict:
    now = datetime.now(timezone.utc)
    return {"date": now.date().isoformat(), "time": now.strftime("%H:%M"), "weekday": now.strftime("%A")}


def fill(path: str, customer: str | None, args: dict) -> str:
    return re.sub(r"\{([a-z_]+)\}", lambda m: quote(str(customer if m[1] == "customer_id" else args[m[1]]), safe=""), path)


class Runner:
    def __init__(self, callstate: httpx.AsyncClient, apps: dict[str, str], app_http: httpx.AsyncClient, clock=time.monotonic,
                 dbs: dict[str, str] | None = None, upstreams: dict[str, str] | None = None, upstream_transport=None):
        self.callstate, self.apps, self.app_http, self.clock = callstate, apps, app_http, clock
        # the closed maps a tool names: sql databases (files) and third-party MCP servers (URLs); a name not here fails
        self.dbs, self.upstreams, self.upstream_transport = dbs or {}, upstreams or {}, upstream_transport
        self.per_call, self.per_app = RateLimit(*PER_CALL_TOOL, clock), RateLimit(*PER_APP, clock)
        self.events: set[asyncio.Task] = set()

    async def servers(self) -> list[dict]:
        """Each registered upstream: name, host:port only (never userinfo or query), reachable, and its tools when it answers."""
        async def one(name: str, url: str) -> dict:
            u = urlsplit(url)
            out = {"name": name, "host": (u.hostname or "") + (f":{u.port}" if u.port else ""), "reachable": False, "tools": []}
            try:
                async with httpx.AsyncClient(timeout=3.0, transport=self.upstream_transport) as http:
                    out["tools"] = await asyncio.wait_for(list_tools(url, http, 3.0), 4.0)
                out["reachable"] = True
            except Exception as e:  # any failure is just "not reachable"
                log.info("upstream %s not listed: %s", name, type(e).__name__)
            return out
        return list(await asyncio.gather(*(one(n, u) for n, u in sorted(self.upstreams.items()))))

    async def call(self, call_id: str, tool: str, arguments: dict, headers: dict | None = None) -> dict:
        """{"ok": True, "result": ...} or {"ok": False, "outcome": code, ...}. Never raises. A relayed bank action answers
        {"ok": True, "status": ..., "body": ...}: call-state's own answer, passed back as it is."""
        t0, version = self.clock(), arguments.get("version") if isinstance(arguments, dict) else None
        out = {"ok": False, "outcome": "failed"}
        try:
            out = await (self.relay(call_id, tool, arguments, headers or {}) if tool in RELAYED else self._run(call_id, tool, arguments))
        except Exception as e:  # a fault here is a failed call, never a dropped one
            log.warning("tool %s failed: %s", tool, type(e).__name__)
        finally:
            over = out.pop("_over", False)  # the value stays here: only the fact goes to call-state
            if isinstance(version, str) and re.fullmatch(r"[a-z0-9]{1,16}", version):
                outcome = out["outcome"] if not out["ok"] else {200: "ok", 403: "refused"}.get(out.get("status", 200), "failed")
                self._event(call_id, tool, version, "over_limit" if over and outcome == "ok" else outcome, self.clock() - t0)
        return out

    async def relay(self, call_id: str, name: str, arguments, headers: dict) -> dict:
        """A bank action, to call-state's own route: it decides and runs it under the call's lock, as when the worker called it.
        Never retried: a second list_transactions renumbers the handles, a second run would be refused or counted twice."""
        body, flow = (arguments.get("body"), arguments.get("flow")) if isinstance(arguments, dict) else (None, None)
        if not (isinstance(body, dict) and isinstance(flow, bool) and set(body) <= set(BODY_KEYS)
                and all(isinstance(v, str) and len(v) <= BODY_KEYS[k] for k, v in body.items())):
            return {"ok": False, "outcome": "bad_params"}
        if not self.per_app.allow("bank"):  # no per-call limit: call-state caps each bank tool per call
            return {"ok": False, "outcome": "rate_limited"}
        try:
            r = await self.callstate.post(f"/calls/{call_id}/action/{name}", json=body, params={"flow": "true"} if flow else None,
                                          headers={k: v for k, v in headers.items() if k in FORWARD}, timeout=5.0)
            return {"ok": True, "status": r.status_code, "body": r.json()}
        except (httpx.HTTPError, ValueError):
            return {"ok": False, "outcome": "unavailable"}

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
            try:
                reason = str(r.json().get("detail", ""))[:64]
            except ValueError:  # a gateway's HTML 403 is still a refusal
                reason = ""
            return {"ok": False, "outcome": "refused", "reason": reason}
        if r.status_code != 200:
            return {"ok": False, "outcome": "unavailable"}
        grant = r.json()
        join_call(call_id, grant.get("traceparent"))  # call-state granted this call's tool: the hop joins the call's trace
        try:
            spec = SPECS[grant.get("backend", "http")].model_validate(grant["spec"])
        except (KeyError, ValidationError):
            return {"ok": False, "outcome": "failed"}
        write = spec.writes
        # a write runs the arguments the caller confirmed, as call-state holds them; the model's are not used
        if (args := check_args(spec, grant.get("pending") if write else args)) is None:
            return {"ok": False, "outcome": "bad_params"}
        target = spec.app if isinstance(spec, HttpSpec) else f"sql:{spec.db}" if isinstance(spec, SqlSpec) \
            else f"mcp:{spec.server}" if isinstance(spec, McpSpec) else "system"
        if not self.per_app.allow(target):
            return {"ok": False, "outcome": "rate_limited"}
        if not isinstance(spec, HttpSpec):
            return await self._other(spec, grant.get("customer"), args, write)
        in_path = set(re.findall(r"\{([a-z_]+)\}", spec.path))
        url = self.apps[spec.app] + fill(spec.path, grant.get("customer"), args)
        rest = {k: v for k, v in args.items() if k not in in_path}  # a write's body, a read's query
        for attempt in range(1 if write else 2):  # a read retries once; a write never does
            last = attempt == (0 if write else 1)
            if attempt:
                await asyncio.sleep(RETRY_DELAY_S)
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
                return done(spec, resp.json())
            except ValueError:
                return {"ok": False, "outcome": "unknown" if write else "failed"}
        return {"ok": False, "outcome": "unavailable"}

    async def _other(self, spec: OpSpec, customer: str | None, args: dict, write: bool) -> dict:
        """sql, system or a third-party MCP tool: one attempt, never retried. A write cut off by the timeout may have run."""
        try:
            if isinstance(spec, SystemSpec):
                data = run_system(spec)
            elif isinstance(spec, SqlSpec):
                if spec.db not in self.dbs:
                    return {"ok": False, "outcome": "failed"}
                rows = await asyncio.wait_for(asyncio.to_thread(run_sql, self.dbs[spec.db], spec, args, customer, write), spec.timeout)
                if spec.items is None and not rows:
                    return {"ok": False, "outcome": "failed", "status": 404}
                data = {spec.items: rows} if spec.items else rows[0]
            else:
                if spec.server not in self.upstreams:
                    return {"ok": False, "outcome": "failed"}
                # the checked arguments only: never the customer, the call id or this server's credentials
                async with httpx.AsyncClient(timeout=spec.timeout, transport=self.upstream_transport) as http:
                    data = await asyncio.wait_for(call_tool(self.upstreams[spec.server], spec.tool, args, http, spec.timeout), spec.timeout)
        except sqlite3.Error:  # the statement failed before its commit: nothing changed
            return {"ok": False, "outcome": "failed"}
        except McpError:  # an error or an answer of the wrong shape: an upstream write may still have run
            return {"ok": False, "outcome": "unknown" if write else "failed"}
        except httpx.ConnectError:
            return {"ok": False, "outcome": "unavailable"}
        except (TimeoutError, httpx.HTTPError):
            return {"ok": False, "outcome": "unknown" if write else "unavailable"}
        try:
            return done(spec, data)
        except ValueError:
            return {"ok": False, "outcome": "unknown" if write else "failed"}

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


def create_app(runner: Runner, tracer_provider=None) -> Starlette:
    server = Server("synapse-mcp")

    @server.call_tool(validate_input=False)  # checked against the pinned body, which only call-state hands out
    async def call_tool(name: str, arguments: dict) -> dict:
        request = server.request_context.request
        call_id = request.headers.get(CALL_HEADER, "") if request is not None else ""
        if not (CALL_ID.fullmatch(call_id) and TOOL.fullmatch(name)):
            return {"ok": False, "outcome": "bad_params"}
        return await runner.call(call_id, name, arguments, {k: v for k, v in request.headers.items() if k in FORWARD})

    manager = StreamableHTTPSessionManager(app=server, stateless=True, json_response=True)

    @asynccontextmanager
    async def lifespan(app):
        async with manager.run():
            yield
        if runner.events:  # the last tool events reach call-state; each one logs its own failure
            await asyncio.wait(runner.events, timeout=3)

    async def healthz(request):
        return JSONResponse({"ok": True})

    async def servers(request):
        return JSONResponse({"items": await runner.servers()})

    app = Starlette(routes=[Route("/healthz", healthz, methods=["GET"]), Route("/servers", servers, methods=["GET"]), Mount("/mcp", app=manager.handle_request)], lifespan=lifespan)
    if provider := tracer_provider or make_provider("mcp"):
        trace_requests(app, "mcp", provider, paths=("/mcp",))  # a tool hop exports only once call-state granted it (join_call)
    return app
