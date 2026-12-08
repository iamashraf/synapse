"""A sample third-party MCP server for the demo: two read tools over fixed data (an exchange rate, a branch's opening
hours). It holds no secret and reaches nothing; the MCP server calls it as the upstream `sample` (MCP_UPSTREAMS)."""
import logging
import os
from contextlib import asynccontextmanager

from mcp.server.lowlevel import Server
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.routing import Mount, Route

from synapse.serving import serve

RATES = {"EUR": "1.0850", "GBP": "1.2710", "JPY": "0.0067", "CHF": "1.1320"}  # USD per unit, fixed
HOURS = {"central": "Mon-Fri 09:00-17:00, Sat 10:00-13:00", "airport": "Daily 06:00-22:00", "harbour": "Mon-Fri 10:00-16:00"}


def answer(name: str, arguments: dict) -> dict:
    """KeyError for an unknown tool or value: the server answers it as a tool error."""
    if name == "rate":
        return {"currency": arguments["currency"], "rate": RATES[arguments["currency"]]}
    if name == "branch_hours":
        return {"branch": arguments["branch"], "hours": HOURS[arguments["branch"]]}
    raise KeyError(name)


def create_app() -> Starlette:
    server = Server("synapse-sample")

    @server.call_tool(validate_input=False)
    async def call_tool(name: str, arguments: dict) -> dict:
        return answer(name, arguments or {})

    manager = StreamableHTTPSessionManager(app=server, stateless=True, json_response=True)

    @asynccontextmanager
    async def lifespan(app):
        async with manager.run():
            yield

    async def healthz(request):
        return JSONResponse({"ok": True})

    return Starlette(routes=[Route("/healthz", healthz, methods=["GET"]), Mount("/mcp", app=manager.handle_request)], lifespan=lifespan)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    # loopback by default; the container sets MCP_SAMPLE_HOST and joins only the internal `apps` network
    serve(create_app(), host=os.environ.get("MCP_SAMPLE_HOST", "127.0.0.1"), port=int(os.environ.get("MCP_SAMPLE_PORT", "8823")))
