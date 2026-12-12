"""Http, sql, system and third-party MCP tools from the agent's pin, run through the MCP server (synapse.mcpserver). The model sees only the owner's title,
note and parameter schema; the server sees only the tool name, the pinned version and the checked arguments.

A read goes straight to the server, which asks call-state first. A write is never run on the model's call: the worker
checks the arguments, call-state keeps them as the pending write, code reads them back with the owner's template, worker
code hears the yes, and only then does the server run the write, with the arguments call-state kept. Any fault is said by
a fixed line: a read offers a person, and a write whose outcome is unknown hands the call to a person. Nothing here ends a call."""
import json
import logging
import os
import re
import time
from datetime import date
from typing import NoReturn

import httpx
from livekit.agents import RunContext, StopResponse, function_tool

from synapse.guard import PUBLIC_VALUE, PUBLIC_VALUES_MAX, mask_display, unquote
from synapse.guard.patterns import NUMBER
from synapse.mcpserver.client import call_tool
from synapse.studio.blocks.tool import ToolDef, args_schema, check_args, read_back, spec_of
from synapse.tls.clients import async_transport
from synapse.tracing import set_studio_tools
from synapse.workers.common import RESULT_MAX, WITHHELD, answer, safe_tool_result
from synapse.workers.connector_tools import BAD_PARAMS, GATE_REASONS, REFUSED

log = logging.getLogger(__name__)
CALL_HEADER = "X-Synapse-Call"
DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")  # a date is not an account number: it passes the mask
TIMESTAMP = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2}(?:\.\d{1,6})?)?(?:Z|[+-]\d{2}:\d{2})?")
CLOCK = re.compile(r"(?<![\d:])(?:[01]?\d|2[0-3]):[0-5]\d(?::[0-5]\d)?(?![\d:])")
KEPT = re.compile(f"({TIMESTAMP.pattern}|{CLOCK.pattern})")
NO_RECORD = "The system has no record of this for the caller. Do not retry; tell the caller."
_TRANSPORT = None  # one mTLS transport per process: it reloads renewed certificates itself


class _Kept(httpx.AsyncBaseTransport):
    """The process's one transport, lent to each call's client: closing that client leaves it open."""

    def __init__(self, inner: httpx.AsyncBaseTransport):
        self.inner = inner

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        return await self.inner.handle_async_request(request)

    async def aclose(self) -> None:
        pass


async def mcp_call(call_id: str, tool: str, arguments: dict, url: str | None = None, transport=None, headers=None) -> dict:
    """One tools/call on the MCP server: its structured answer. McpError or an httpx error when there is none.
    shortcut: a stateless session per call (initialize + call, two requests); keep one session per call if latency shows."""
    global _TRANSPORT
    url = url or os.environ.get("MCP_URL", "http://127.0.0.1:8822/mcp/")
    if transport is None:
        if _TRANSPORT is None:
            _TRANSPORT = _Kept(async_transport(url) or httpx.AsyncHTTPTransport())
        transport = _TRANSPORT
    async with httpx.AsyncClient(headers={**(headers or {}), CALL_HEADER: call_id}, timeout=8.0, transport=transport) as http:
        return await call_tool(url, tool, arguments, http)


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
    """The result as the model gets it: a field the owner declared public passes whole, a route_above field is withheld (the
    model never learns the limit's side), every other value is masked."""
    keep, limit = spec.public_fields, {f.name for f in spec.result if f.route_above is not None}
    row = lambda r: {k: "[number withheld]" if k in limit else x if k in keep else _masked(x) for k, x in r.items()} if isinstance(r, dict) else _masked(r)  # noqa: E731
    if (found := spec.listed(result)) is not None:
        return {**_masked({k: x for k, x in result.items() if k != spec.items}), spec.items: [row(r) for r in found]}
    return row(result)


def _parsed(out):
    try:
        return json.loads(unquote(out, "tool_result") if isinstance(out, str) else out)  # run_read returns the model's quoted form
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


def _unavailable(context: RunContext, tool: str, code: str) -> NoReturn:
    """The fixed line, with the offer of a person where the agent can hand the call over; the model adds nothing."""
    log.warning("call %s: tool_unavailable tool=%s reason=%s", context.userdata.call_id, tool, code)
    ln = context.userdata.lines
    offer = any(getattr(t, "id", None) == "request_human" for t in getattr(context.session.current_agent, "tools", ()))
    context.session.say(f"{ln.TOOL_UNAVAILABLE} {ln.HUMAN_OFFER}" if offer else ln.TOOL_UNAVAILABLE)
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
        text = safe_tool_result(json.dumps(_model_view(out.get("result"), spec_of(td)), ensure_ascii=False))
        if text == WITHHELD:  # the screen kept the result from the model: one audit row, never the text
            context.userdata.client.refused_soon("result_withheld")
        return text
    if (text := _refused(out)) is not None:
        return text
    if out.get("status") == 404:
        return NO_RECORD
    _unavailable(context, name, str(out.get("outcome")))


async def run_write(host, context: RunContext, name: str, version: str, td: ToolDef, args: dict) -> str:
    deps = context.userdata
    if not host._claim_turn("action"):
        raise StopResponse()
    async with deps.freeze_lock:  # one confirmation at a time per call, shared with the bank actions: call-state keeps one pending write
        return await _write(context, name, version, td, args)


async def _write(context: RunContext, name: str, version: str, td: ToolDef, args: dict) -> str:
    from synapse.workers.confirm import ConfirmedAction
    from synapse.workers.tools.account import bank_down
    from synapse.workers.tools.freeze import held_by_person
    deps = context.userdata
    ln, client = deps.lines, deps.client
    try:
        r = await client.tool_write(name, version, args)
    except Exception as e:
        bank_down(context, e)
    if held_by_person(r):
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
        context.session.say(ln.CHANGE_FAILED)
        raise StopResponse()
    result = outcome.result
    if result is None and getattr(deps, "fault", None) is not None:  # a person is taking the call: nothing is said over them
        raise StopResponse()
    if result is None:
        context.session.say(ln.CHANGE_NOT_CONFIRMED)
        raise StopResponse()
    if held_by_person(result):
        raise StopResponse()
    if result.get("ok"):
        # said by code, like every other end of a write: the model, asked to word it, called the change "already saved"
        context.session.say(ln.CHANGE_DONE)
        raise StopResponse()
    if result.get("outcome") == "unknown":
        await _to_person(context, ln.CHANGE_UNKNOWN)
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
        started, out = time.perf_counter(), None
        try:
            out = await (run_read(host, context, name, version, args, td) if not spec.writes
                         else run_write(host, context, name, version, td, args))
            return out
        finally:  # the turn's evidence: a result shows only the fields the pinned version declares public (shown, public)
            if (evidence := getattr(context.userdata, "evidence", None)) is not None:
                evidence.tool(name, time.perf_counter() - started, args=args, result=out,
                              shown=explained(out, spec) if spec.public_fields else None,
                              public=public_values(out, spec))
    return run
