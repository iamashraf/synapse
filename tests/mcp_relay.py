"""Test helper: the worker's bank actions through an in-process MCP server, as with MCP_URL set in the stack.

`enable(monkeypatch, apps)` sets MCP_URL, so every CallStateClient built after it relays its bank actions, and points the
worker's MCP transport at a server whose call-state is the app in `apps()` that holds the request's call (seen with the
`mcp` peer). Each HTTP request gets its own server instance: the stateless session manager runs once per instance."""
import httpx

from synapse.mcpserver.app import CALL_HEADER, Runner, create_app
from synapse.workers import mcp_tools
from tests.peer import Peer


class McpPerRequest(httpx.AsyncBaseTransport):
    def __init__(self, apps, fail=False):
        self.apps, self.fail, self.runners = apps, fail, {}

    async def handle_async_request(self, request):
        if self.fail:
            raise httpx.ConnectError("mcp down", request=request)
        app = create_app(self.server(request.headers.get(CALL_HEADER)))
        async with app.router.lifespan_context(app):
            resp = await httpx.ASGITransport(Peer(app, "agent")).handle_async_request(request)
            content = await resp.aread()
        return httpx.Response(resp.status_code, headers=resp.headers, content=content, request=request)

    def server(self, call_id) -> Runner:
        app = next(a for a in reversed(self.apps()) if call_id in a.state.calls)
        if id(app) not in self.runners:
            callstate = httpx.AsyncClient(transport=httpx.ASGITransport(Peer(app, "mcp")), base_url="http://localhost:8800")
            self.runners[id(app)] = Runner(callstate, {}, httpx.AsyncClient())
        return self.runners[id(app)]


def enable(monkeypatch, apps) -> McpPerRequest:
    t = McpPerRequest(apps)
    monkeypatch.setenv("MCP_URL", "http://mcp/mcp/")
    monkeypatch.setitem(mcp_tools._TRANSPORTS, "http://mcp/mcp/", t)
    return t
