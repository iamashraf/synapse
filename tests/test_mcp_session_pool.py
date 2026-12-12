"""The MCP session a call keeps open: one initialize for many requests, per-request headers, no resend after a fault."""
import asyncio
import json

import httpx
import pytest
from mcp.server.lowlevel import Server
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from starlette.applications import Starlette
from starlette.routing import Mount

from synapse.workers import mcp_tools

pytestmark = pytest.mark.anyio
URL = "http://mcp/mcp/"


def server_app(seen):
    server = Server("t")

    @server.call_tool(validate_input=False)
    async def call_tool(name, arguments):
        return {"ok": True, "n": arguments.get("n")}
    manager = StreamableHTTPSessionManager(app=server, stateless=True, json_response=True)

    async def spy(scope, receive, send):
        if scope["type"] == "http":
            h = dict(scope["headers"])
            seen.append((h.get(b"authorization"), h.get(b"x-synapse-call")))
        await manager.handle_request(scope, receive, send)
    return Starlette(routes=[Mount("/mcp", app=spy)]), manager


async def test_one_session_serves_many_requests_each_with_its_own_headers(monkeypatch):
    seen, inits = [], []
    app, manager = server_app(seen)

    class Counting(httpx.AsyncBaseTransport):
        inner = httpx.ASGITransport(app)

        async def handle_async_request(self, request):
            if b'"initialize"' in request.content:
                inits.append(1)
            return await self.inner.handle_async_request(request)
    async with manager.run():
        monkeypatch.setitem(mcp_tools._TRANSPORTS, URL, mcp_tools._Kept(Counting()))
        one = await asyncio.wait_for(mcp_tools.mcp_call("c1", "t", {"n": 1}, url=URL, headers={"authorization": "Bearer a"}), 10)
        two = await asyncio.wait_for(mcp_tools.mcp_call("c1", "t", {"n": 2}, url=URL, headers={"authorization": "Bearer b"}), 10)
        assert (one["n"], two["n"]) == (1, 2) and len(inits) == 1
        posted = [s for s in seen if s[0]]
        assert [p[0] for p in posted] == [b"Bearer a", b"Bearer b"] and all(p[1] == b"c1" for p in posted)
        await mcp_tools.close_call("c1")
        await asyncio.sleep(0.2)
        assert "c1" not in {k[1] for k in mcp_tools._POOL}


async def test_a_fault_ends_the_session_and_the_request_is_not_sent_again(monkeypatch):
    sent = []

    class Down(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request):
            body = json.loads(request.content or b"{}")
            sent.append(body.get("method"))
            if body.get("method") == "initialize":
                return httpx.Response(200, json={"jsonrpc": "2.0", "id": body["id"], "result": {
                    "protocolVersion": "2025-03-26", "capabilities": {}, "serverInfo": {"name": "x", "version": "1"}}})
            if body.get("method") == "tools/call":
                return httpx.Response(500)
            return httpx.Response(202)
    monkeypatch.setitem(mcp_tools._TRANSPORTS, URL, mcp_tools._Kept(Down()))
    with pytest.raises(ConnectionError):
        await asyncio.wait_for(mcp_tools.mcp_call("c2", "t", {}, url=URL), 10)
    assert sent.count("tools/call") == 1
    await asyncio.sleep(0.05)
    assert ("c2") not in {k[1] for k in mcp_tools._POOL}
