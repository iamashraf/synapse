"""One MCP tools/call over a given HTTP client: the structured answer, or McpError. Used by the worker (to reach this
server) and by this server (to reach a third-party MCP server)."""
from datetime import timedelta

import httpx


class McpError(Exception):
    pass


def structured(res) -> dict:
    if res.isError or not isinstance(res.structuredContent, dict):
        raise McpError("no structured answer")
    return res.structuredContent


async def call_tool(url: str, tool: str, arguments: dict, http: httpx.AsyncClient, timeout: float = 8.0) -> dict:
    from mcp import ClientSession, types
    from mcp.client.streamable_http import streamable_http_client
    async with streamable_http_client(url, http_client=http) as (r, w, _), \
            ClientSession(r, w, read_timeout_seconds=timedelta(seconds=timeout)) as s:
        await s.initialize()
        # the request itself: ClientSession.call_tool would also fetch tools/list to check an output schema, and tools come from the pin
        res = await s.send_request(types.ClientRequest(types.CallToolRequest(
            params=types.CallToolRequestParams(name=tool, arguments=arguments))), types.CallToolResult)
    return structured(res)


async def list_tools(url: str, http: httpx.AsyncClient, timeout: float = 3.0) -> list[dict]:
    """tools/list of a third-party server: each tool's name and the first line of its description."""
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client
    async with streamable_http_client(url, http_client=http) as (r, w, _), \
            ClientSession(r, w, read_timeout_seconds=timedelta(seconds=timeout)) as s:
        await s.initialize()
        got = await s.list_tools()
    return [{"name": t.name, "description": (t.description or "").strip().split("\n")[0][:200]} for t in got.tools]
