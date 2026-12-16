"""Http, sql, system and third-party MCP tools from the agent's pin, run through the MCP server (synapse.mcpserver). The model sees only the owner's title,
note and parameter schema; the server sees only the tool name, the pinned version and the checked arguments.

A read goes straight to the server, which asks call-state first. A write is never run on the model's call: the worker
checks the arguments, call-state keeps them as the pending write, code reads them back with the owner's template, worker
code hears the yes, and only then does the server run the write, with the arguments call-state kept. Any fault is said by
a fixed line: a read offers a person, and a write whose outcome is unknown hands the call to a person. Nothing here ends a call."""
import asyncio
import json
import logging
import os
import re
import time
from datetime import date, timedelta
from typing import NoReturn

import httpx
from livekit.agents import RunContext, StopResponse, function_tool

from synapse.guard import PUBLIC_VALUE, PUBLIC_VALUES_MAX, mask_display, unquote
from synapse.guard.patterns import NUMBER
from synapse.mcpserver.client import structured
from synapse.studio.blocks.tool import ToolDef, args_schema, check_args, read_back, spec_of
from synapse.tls.clients import async_transport
from synapse.tracing import emit_span, set_studio_tools
from synapse.workers.common import RESULT_MAX, WITHHELD, answer, safe_tool_result
from synapse.workers.connector_tools import BAD_PARAMS, GATE_REASONS, REFUSED

log = logging.getLogger(__name__)
CALL_HEADER = "X-Synapse-Call"
DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")  # a date is not an account number: it passes the mask
TIMESTAMP = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2}(?:\.\d{1,6})?)?(?:Z|[+-]\d{2}:\d{2})?")
CLOCK = re.compile(r"(?<![\d:])(?:[01]?\d|2[0-3]):[0-5]\d(?::[0-5]\d)?(?![\d:])")
KEPT = re.compile(f"({TIMESTAMP.pattern}|{CLOCK.pattern})")
NO_RECORD = "The system has no record of this for the caller. Do not retry; tell the caller."
# after a result over its limit (call-state holds the offer and takes the flow's over_limit edge only on the yes)
OVER_LIMIT_OFFER = ("A value in this result is over the limit you may handle, so it is withheld: never guess or state it. Offer to "
                    "connect the caller to a member of our team, and call request_human only if they say yes. If they say no, "
                    "keep helping them without that value.")
IDLE_S = 120.0  # an unused session closes itself: a call that ends without close_call leaves nothing behind
_TRANSPORTS: dict[str, "_Kept"] = {}  # one mTLS transport per URL and process: it reloads renewed certificates itself
_POOL: dict[tuple[str, str], "_Session"] = {}


class _Kept(httpx.AsyncBaseTransport):
    """The process's transport for a URL, lent to each call's client: closing that client leaves it open."""

    def __init__(self, inner: httpx.AsyncBaseTransport):
        self.inner = inner

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        return await self.inner.handle_async_request(request)

    async def aclose(self) -> None:
        pass


class _Dropped(Exception):
    """The session closed before this request was sent, so nothing ran: safe to open a new one and send again."""


class _Session:
    """One open MCP session for one call. Its own task holds the client's contexts, since the transport's task group has to
    be entered and left by one task. Requests run one at a time, each with its own headers (the token, caller sid, trace and
    cost of that request). Any error ends the session; a request already sent is never sent again."""

    def __init__(self, url: str, call_id: str, transport):
        self.key, self.url, self.call_id, self.transport = (url, call_id), url, call_id, transport
        self.loop = asyncio.get_running_loop()
        self.headers: dict = {}
        self.closed = False
        self._sent: asyncio.Future | None = None  # the request in flight: the transport can fail it without a reply
        self._jobs: asyncio.Queue = asyncio.Queue()
        self._ready = self.loop.create_future()
        self._task = asyncio.create_task(self._run())

    async def _stamp(self, request: httpx.Request) -> None:
        request.headers.update(self.headers)

    async def _run(self) -> None:
        from mcp import ClientSession, types
        from mcp.client.streamable_http import streamable_http_client
        try:
            async with httpx.AsyncClient(headers={CALL_HEADER: self.call_id}, timeout=8.0, transport=self.transport,
                                         event_hooks={"request": [self._stamp]}) as http, \
                    streamable_http_client(self.url, http_client=http) as (r, w, _), \
                    ClientSession(r, w, read_timeout_seconds=timedelta(seconds=8.0)) as s:
                await s.initialize()
                self._ready.set_result(None)
                while True:
                    try:
                        job = await asyncio.wait_for(self._jobs.get(), IDLE_S)
                    except TimeoutError:
                        return
                    if job is None:
                        return
                    req, headers, fut = job
                    self.headers, self._sent = headers, fut
                    try:
                        # the request itself: ClientSession.call_tool would also fetch tools/list, and tools come from the pin
                        res = await s.send_request(types.ClientRequest(req), types.CallToolResult)
                    except Exception as e:
                        if not fut.done():
                            fut.set_exception(e)
                        return
                    if not fut.done():
                        fut.set_result(res)
        except Exception as e:
            if not self._ready.done():
                self._ready.set_exception(e)
        finally:
            self.closed = True
            if self._sent is not None and not self._sent.done():
                self._sent.set_exception(ConnectionError("mcp session failed"))
            if _POOL.get(self.key) is self:
                del _POOL[self.key]
            while not self._jobs.empty():
                if (job := self._jobs.get_nowait()) is not None and not job[2].done():
                    job[2].set_exception(_Dropped())

    async def call(self, tool: str, arguments: dict, headers: dict) -> dict:
        from mcp import types
        await self._ready
        if self.closed:
            raise _Dropped()
        fut = self.loop.create_future()
        self._jobs.put_nowait((types.CallToolRequest(params=types.CallToolRequestParams(name=tool, arguments=arguments)), headers, fut))
        return structured(await fut)

    def close(self) -> None:
        self._jobs.put_nowait(None)


async def close_call(call_id: str) -> None:
    """The call is over: close its MCP sessions."""
    for key, s in list(_POOL.items()):
        if key[1] == call_id:
            s.close()


async def mcp_call(call_id: str, tool: str, arguments: dict, url: str | None = None, transport=None, headers=None) -> dict:
    """One tools/call on the MCP server: its structured answer. McpError or an httpx error when there is none. The server is
    stateless, so a call's session is kept open between its requests only to skip the initialize round trip: each request
    still carries its own headers. A given transport (tests) gets a session of its own for this one request."""
    url = url or os.environ.get("MCP_URL", "http://127.0.0.1:8822/mcp/")
    headers = headers or {}
    if transport is not None:
        s = _Session(url, call_id, transport)
        try:
            return await s.call(tool, arguments, headers)
        finally:
            s.close()
    if url not in _TRANSPORTS:
        _TRANSPORTS[url] = _Kept(async_transport(url) or httpx.AsyncHTTPTransport())
    for attempt in range(2):
        s = _POOL.get((url, call_id))
        if s is None or s.closed or s.loop is not asyncio.get_running_loop():
            s = _POOL[(url, call_id)] = _Session(url, call_id, _TRANSPORTS[url])
        try:
            return await s.call(tool, arguments, headers)
        except _Dropped:
            if attempt:
                raise ConnectionError("mcp session closed") from None


class BankRelay(httpx.AsyncBaseTransport):
    """The call-state client's transport when MCP_URL is set: a bank action (catalogue.RELAYED) goes through the MCP server,
    which hands it to call-state's same route with this request's token, caller sid and agent claim; call-state's answer
    comes back as it is. Every other request, and the client's hooks, are as before. No server: a transport error, as when
    call-state is down."""
    ACTION = re.compile(r"/calls/([A-Za-z0-9_-]{1,64})/action/([a-z_]+)")
    FORWARD = ("authorization", "x-synapse-agent", "x-caller-sid", "x-synapse-cost", "x-synapse-model", "traceparent", "tracestate")

    def __init__(self, inner: httpx.AsyncBaseTransport, url: str):
        self.inner, self.url = inner, url

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        from synapse.studio.catalogue import RELAYED
        m = self.ACTION.fullmatch(request.url.path)
        if request.method != "POST" or m is None or m[2] not in RELAYED:
            return await self.inner.handle_async_request(request)
        args = {"version": "builtin", "body": json.loads(await request.aread() or b"{}"), "flow": request.url.params.get("flow") == "true"}
        try:
            out = await mcp_call(m[1], m[2], args, url=self.url, headers={k: v for k, v in request.headers.items() if k in self.FORWARD})
        except (httpx.TimeoutException, TimeoutError) as e:  # a write may have run: not a refused connection
            raise httpx.ReadTimeout(f"mcp server: {type(e).__name__}", request=request) from e
        except Exception as e:
            raise httpx.ConnectError(f"mcp server: {type(e).__name__}", request=request) from e
        if out.get("ok") and isinstance(out.get("status"), int):
            return httpx.Response(out["status"], json=out.get("body"), request=request)
        return httpx.Response(503, json={"detail": str(out.get("outcome", "failed"))}, request=request)

    async def aclose(self) -> None:
        await self.inner.aclose()


def _masked(v):
    if isinstance(v, dict):
        return {k: _masked(x) for k, x in v.items()}
    if isinstance(v, list):
        return [_masked(x) for x in v]
    if isinstance(v, int) and not isinstance(v, bool):
        return "[number withheld]" if NUMBER.fullmatch(str(v)) else v  # a card or account number held as a JSON number
    if not isinstance(v, str):
        return v
    if DATE.fullmatch(v):
        return _date(v)
    # a time or an ISO timestamp is kept whole; only the text between them is masked, so "06:00-22:00" is not one number
    return "".join(_date(p[:10]) + " " + p[11:] if TIMESTAMP.fullmatch(p) else p if CLOCK.fullmatch(p) else mask_display(p)
                   for p in KEPT.split(v) if p)


def _model_view(result, spec):
    """The result as the model gets it: a field the owner declared public passes whole, a route_above field above its limit (or
    not a whole number) is withheld, as code routes that call, every other value is masked."""
    keep, limit = spec.public_fields, {f.name: f for f in spec.result if f.route_above is not None}
    held = lambda k, x: k in limit and (type(x) is not int or limit[k].over(x))  # noqa: E731
    row = lambda r: {k: "[number withheld]" if held(k, x) else x if k in keep else _masked(x) for k, x in r.items()} if isinstance(r, dict) else _masked(r)  # noqa: E731
    if (found := spec.listed(result)) is not None:
        return {**_masked({k: x for k, x in result.items() if k != spec.items}), spec.items: [row(r) for r in found]}
    return row(result)


def _over(result, spec) -> bool:
    """A whole-number field of the result is above its route_above (the MCP server's own test, so the two agree)."""
    limit = {f.name: f for f in spec.result if f.route_above is not None}
    return any(isinstance(r, dict) and any(k in limit and limit[k].over(x) for k, x in r.items()) for r in spec.rows(result))


def _parsed(out):
    try:
        # run_read returns the model's quoted form, with the offer note after it on a result over its limit
        return json.loads(unquote(out.removesuffix(f"\n{OVER_LIMIT_OFFER}"), "tool_result") if isinstance(out, str) else out)
    except (TypeError, ValueError):
        return None


def public_values(out, spec) -> list[str]:
    """The values of the tool's declared-public fields, as `explained` prints them: the worker's own marker, for the layers
    after it (call-state, the console) to leave unmasked. Built from the spec's field names only, never from text in the
    result; a value that is not a plain string or number of the safe shape is left out, so it stays masked."""
    data = _parsed(out)
    found = [x for r in spec.rows(data) if isinstance(r, dict) for k, x in r.items() if k in spec.public_fields
             and isinstance(x, str | int | float) and not isinstance(x, bool)]
    shown = [x if isinstance(x, str) else json.dumps(x) for x in found]
    return list(dict.fromkeys(v for v in shown if re.fullmatch(PUBLIC_VALUE, v)))[:PUBLIC_VALUES_MAX]


def explained(out, spec) -> str | None:
    """What Explain shows of a read whose tool declares public fields: their values, and "[withheld]" for each other."""
    data = _parsed(out)
    if data is None:
        return None
    data = spec.shown(data)
    return None if data is None else json.dumps(data, ensure_ascii=False)[:RESULT_MAX]


def _date(v: str) -> str:
    """An ISO date from 2011 on in the form the masker keeps ("10 December 2026"): quoted back as ISO, it is withheld.
    Any other date (a birth year, no such day) passes as it came."""
    try:
        d = date.fromisoformat(v)
    except ValueError:
        return v
    return f"{d.day} {d:%B %Y}" if 2011 <= d.year <= 2099 else v


def _refused(out: dict) -> str | None:
    """The model's text for a refusal; None when the outcome is not one."""
    if out.get("outcome") == "refused":
        return f"Refused: {REFUSED.get(GATE_REASONS.get(out.get('reason'), 'tool_denied'), REFUSED['tool_denied'])}. Do not retry; explain to the caller."
    if out.get("outcome") == "rate_limited":
        return f"Refused: {REFUSED['tool_cap']}. Do not retry; explain to the caller."
    if out.get("outcome") == "bad_params":
        return BAD_PARAMS
    return None


def _person_tool(context: RunContext) -> bool:
    """The agent can hand the call to a person: it has the request_human tool."""
    return any(getattr(t, "id", None) == "request_human" for t in getattr(context.session.current_agent, "tools", ()))


def _unavailable(context: RunContext, tool: str, code: str) -> NoReturn:
    """The fixed line, with the offer of a person where the agent can hand the call over; the model adds nothing."""
    log.warning("call %s: tool_unavailable tool=%s reason=%s", context.userdata.call_id, tool, code)
    ln = context.userdata.lines
    context.session.say(f"{ln.TOOL_UNAVAILABLE} {ln.HUMAN_OFFER}" if _person_tool(context) else ln.TOOL_UNAVAILABLE)
    raise StopResponse()


async def _to_person(context: RunContext, line: str):
    """A write whose outcome is unknown: the caller hears why, and code hands the call to a person."""
    from synapse.workers.human import hand_to_person, start_fault_handoff
    deps, session = context.userdata, context.session
    session.say(line)
    if not await hand_to_person(deps, session, "cannot_help", trigger="ai_flag"):
        start_fault_handoff(deps, session, said=True)
    raise StopResponse()


async def run_read(host, context: RunContext, name: str, version: str, args: dict, td: ToolDef) -> str:
    try:
        async with host.checking(context):
            out = await mcp_call(context.userdata.call_id, name, {"version": version, "args": args})
    except Exception as e:
        _unavailable(context, name, type(e).__name__)
    if out.get("ok"):
        spec = spec_of(td)
        text = safe_tool_result(json.dumps(_model_view(out.get("result"), spec), ensure_ascii=False))
        if text == WITHHELD:  # the screen kept the result from the model: one audit row, never the text
            context.userdata.client.refused_soon("result_withheld")
        elif _over(out.get("result"), spec) and _person_tool(context):
            text = f"{text}\n{OVER_LIMIT_OFFER}"
        return text
    if (text := _refused(out)) is not None:
        return text
    if out.get("status") == 404:
        return NO_RECORD
    _unavailable(context, name, str(out.get("outcome")))


async def run_write(host, context: RunContext, name: str, version: str, td: ToolDef, args: dict, span: dict) -> str:
    """span["outcome"]: how a write that ends in StopResponse ended, for its tool.call moment."""
    deps = context.userdata
    if not host._claim_turn("action"):
        span["outcome"] = "refused"
        raise StopResponse()
    async with deps.freeze_lock:  # one confirmation at a time per call, shared with the bank actions: call-state keeps one pending write
        return await _write(context, name, version, td, args, span)


async def _write(context: RunContext, name: str, version: str, td: ToolDef, args: dict, span: dict) -> str:
    from synapse.workers.confirm import ConfirmedAction
    from synapse.workers.tools.account import bank_down
    from synapse.workers.tools.freeze import held_by_person
    deps = context.userdata
    ln, client = deps.lines, deps.client
    try:
        r = await client.tool_write(name, version, args)
    except Exception as e:
        span["outcome"] = "unavailable"
        bank_down(context, e)
    if held_by_person(r):
        span["outcome"] = "refused"
        raise StopResponse()
    if "refused" in r:
        return _refused({"outcome": "refused", "reason": r["refused"]}) if r["refused"] != "bad arguments" else BAD_PARAMS
    pending = r["pending"]

    async def act() -> dict:
        try:
            return await mcp_call(deps.call_id, name, {"version": version, "args": {}, "pending": pending})
        except Exception as e:  # the server may have run it: never said to be done or not done
            log.warning("call %s: write %s lost: %s", deps.call_id, name, type(e).__name__)
            return {"ok": False, "outcome": "unknown"}
    try:
        outcome = await ConfirmedAction(read_back(spec_of(td), args), lambda: client.tool_confirm(pending), act,
                                        decide=lambda text: answer(text, "", ""), ask_again=ln.CHANGE_ASK_AGAIN, channel=deps.channel)
    except Exception as e:
        log.warning("call %s: write confirmation failed: %s", deps.call_id, type(e).__name__)
        span["outcome"] = "error"
        context.session.say(ln.CHANGE_FAILED)
        raise StopResponse()
    result = outcome.result
    span["outcome"] = "refused"  # not confirmed, or a person holds the call: nothing ran
    if result is None and getattr(deps, "fault", None) is not None:  # a person is taking the call: nothing is said over them
        raise StopResponse()
    if result is None:
        context.session.say(ln.CHANGE_NOT_CONFIRMED)
        raise StopResponse()
    if held_by_person(result):
        raise StopResponse()
    if result.get("ok"):
        span["outcome"] = "ok"
        # said by code, like every other end of a write: the model, asked to word it, called the change "already saved"
        context.session.say(ln.CHANGE_DONE)
        raise StopResponse()
    if result.get("outcome") == "unknown":
        span["outcome"] = "unknown"
        await _to_person(context, ln.CHANGE_UNKNOWN)
    span["outcome"] = "error"
    context.session.say(ln.CHANGE_FAILED)  # refused, confirm refused, the app said no, or never sent: nothing changed
    raise StopResponse()


def make_tools(host, http: tuple) -> list:
    """One LiveKit tool per pinned tool the MCP server runs. It also tells the trace exporter which of them are public."""
    set_studio_tools({name: spec_of(td) for name, _, td in http})
    out = []
    for name, version, td in http:
        schema = {"name": name, "description": f"{td.title}. {td.note}".strip(" ."), "parameters": args_schema(spec_of(td))}
        out.append(function_tool(_runner(host, name, version, td), raw_schema=schema))
    return out


def _runner(host, name, version, td):
    spec = spec_of(td)
    # a closure, not default parameters: LiveKit looks up a type hint for every parameter of the tool function
    async def run(raw_arguments: dict, context: RunContext) -> str:
        if (args := check_args(spec, raw_arguments)) is None:
            context.userdata.client.refused_soon("input_over_limit")  # no call-state call ran: this is its only audit row
            return BAD_PARAMS
        started, out, span = time.perf_counter(), None, {"outcome": "ok"}
        try:
            out = await (run_read(host, context, name, version, args, td) if not spec.writes
                         else run_write(host, context, name, version, td, args, span))
            if out == BAD_PARAMS or out.startswith("Refused:"):
                span["outcome"] = "refused"
            return out
        except StopResponse:  # a read stops only on its fixed unavailable line; a write set how it ended
            if not spec.writes:
                span["outcome"] = "unavailable"
            raise
        except BaseException:
            span["outcome"] = "error"
            raise
        finally:  # the turn's evidence: a result shows only the fields the pinned version declares public (shown, public)
            seconds = time.perf_counter() - started
            if (evidence := getattr(context.userdata, "evidence", None)) is not None:
                evidence.tool(name, seconds, args=args, result=out,
                              shown=explained(out, spec) if spec.public_fields else None,
                              public=public_values(out, spec))
            # the tool.call moment: its span in the trace, and the tool panels' synapse.moments and synapse.tool.duration
            emit_span("tool.call", {"synapse.tool.name": name, "synapse.tool.kind": "connector", "synapse.tool.outcome": span["outcome"],
                                    "synapse.tool.latency_s": round(seconds, 3)}, getattr(context.userdata, "call_id", ""))
    return run
