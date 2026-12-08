"""Http tools from the agent's pin, run through the MCP server (synapse.mcpserver). The model sees only the owner's title,
note and parameter schema; the server sees only the tool name, the pinned version and the checked arguments.

A read goes straight to the server, which asks call-state first. A write is never run on the model's call: the worker
checks the arguments, call-state keeps them as the pending write, code reads them back with the owner's template, worker
code hears the yes, and only then does the server run the write, with the arguments call-state kept. Any fault is said by
a fixed line: a read offers a person, and a write whose outcome is unknown hands the call to a person. Nothing here ends a call."""
import json
import logging
import os
import re
from datetime import timedelta

import httpx
from livekit.agents import RunContext, StopResponse, function_tool

from synapse.guard import mask_display
from synapse.studio.blocks.tool import ToolDef, args_schema, check_args, read_back
from synapse.tls.clients import async_transport
from synapse.workers.common import answer, safe_tool_result
from synapse.workers.connector_tools import BAD_PARAMS, GATE_REASONS, REFUSED

log = logging.getLogger(__name__)
CALL_HEADER = "X-Synapse-Call"
DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")  # a date is not an account number: it passes the mask
NO_RECORD = "The system has no record of this for the caller. Do not retry; tell the caller."
_TRANSPORT = None  # one mTLS transport per process: it reloads renewed certificates itself


class McpError(Exception):
    pass


class _Kept(httpx.AsyncBaseTransport):
    """The process's one transport, lent to each call's client: closing that client leaves it open."""

    def __init__(self, inner: httpx.AsyncBaseTransport):
        self.inner = inner

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        return await self.inner.handle_async_request(request)

    async def aclose(self) -> None:
        pass


async def mcp_call(call_id: str, tool: str, arguments: dict, url: str | None = None, transport=None) -> dict:
    """One tools/call on the MCP server: its structured answer. McpError or an httpx error when there is none.
    shortcut: a stateless session per call (initialize + call, two requests); keep one session per call if latency shows."""
    from mcp import ClientSession, types
    from mcp.client.streamable_http import streamable_http_client
    global _TRANSPORT
    url = url or os.environ.get("MCP_URL", "http://127.0.0.1:8822/mcp/")
    if transport is None:
        if _TRANSPORT is None:
            _TRANSPORT = _Kept(async_transport(url) or httpx.AsyncHTTPTransport())
        transport = _TRANSPORT
    async with httpx.AsyncClient(headers={CALL_HEADER: call_id}, timeout=8.0, transport=transport) as http, \
            streamable_http_client(url, http_client=http) as (r, w, _), \
            ClientSession(r, w, read_timeout_seconds=timedelta(seconds=8)) as s:
        await s.initialize()
        # the request itself: ClientSession.call_tool would also fetch tools/list to check an output schema, and tools come from the pin
        res = await s.send_request(types.ClientRequest(types.CallToolRequest(
            params=types.CallToolRequestParams(name=tool, arguments=arguments))), types.CallToolResult)
    if res.isError or not isinstance(res.structuredContent, dict):
        raise McpError("no structured answer")
    return res.structuredContent


def _masked(v):
    if isinstance(v, dict):
        return {k: _masked(x) for k, x in v.items()}
    if isinstance(v, list):
        return [_masked(x) for x in v]
    return mask_display(v) if isinstance(v, str) and not DATE.fullmatch(v) else v


def _refused(out: dict) -> str | None:
    """The model's text for a refusal; None when the outcome is not one."""
    if out.get("outcome") == "refused":
        return f"Refused: {REFUSED.get(GATE_REASONS.get(out.get('reason'), 'tool_denied'), REFUSED['tool_denied'])}. Do not retry; explain to the caller."
    if out.get("outcome") == "rate_limited":
        return f"Refused: {REFUSED['tool_cap']}. Do not retry; explain to the caller."
    if out.get("outcome") == "bad_params":
        return BAD_PARAMS
    return None


def _unavailable(context: RunContext, tool: str, code: str):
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


async def run_read(host, context: RunContext, name: str, version: str, args: dict) -> str:
    try:
        async with host.checking(context):
            out = await mcp_call(context.userdata.call_id, name, {"version": version, "args": args})
    except Exception as e:
        _unavailable(context, name, type(e).__name__)
    if out.get("ok"):
        return safe_tool_result(json.dumps(_masked(out.get("result")), ensure_ascii=False))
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
        outcome = await ConfirmedAction(read_back(td.http, args), lambda: client.tool_confirm(pending), act,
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
        return safe_tool_result(json.dumps(_masked(result.get("result")), ensure_ascii=False)) + \
            " The caller confirmed this change and it is done. Tell them briefly."
    if result.get("outcome") == "unknown":
        await _to_person(context, ln.CHANGE_UNKNOWN)
    context.session.say(ln.CHANGE_FAILED)  # refused, confirm refused, the app said no, or never sent: nothing changed
    raise StopResponse()


def make_tools(host, http: tuple) -> list:
    """One LiveKit tool per pinned http tool."""
    out = []
    for name, version, td in http:
        schema = {"name": name, "description": f"{td.title}. {td.note}".strip(" ."), "parameters": args_schema(td.http)}

        async def run(raw_arguments: dict, context: RunContext, name=name, version=version, td=td) -> str:
            if (args := check_args(td.http, raw_arguments)) is None:
                return BAD_PARAMS
            if td.http.method == "GET":
                return await run_read(host, context, name, version, args)
            return await run_write(host, context, name, version, td, args)
        out.append(function_tool(run, raw_schema=schema))
    return out
