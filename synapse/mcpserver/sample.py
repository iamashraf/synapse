"""A sample third-party MCP server for the demo: read tools over fixed data (an exchange rate, a branch's opening hours, a
customer's loan, an order and its refund quote) and one write, `refund`, which changes nothing and refuses an order over
REFUND_LIMIT. It holds no secret and reaches nothing; the MCP server calls it as the upstream `sample` (MCP_UPSTREAMS)."""
from synapse.logsetup import configure_logging
import os
from contextlib import asynccontextmanager

from mcp.server.lowlevel import Server
from mcp.types import Tool
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.routing import Mount, Route

from synapse.serving import serve

RATES = {"EUR": "1.0850", "GBP": "1.2710", "JPY": "0.0067", "CHF": "1.1320"}  # USD per unit, fixed
HOURS = {"central": "Mon-Fri 09:00-17:00, Sat 10:00-13:00", "airport": "Daily 06:00-22:00", "harbour": "Mon-Fri 10:00-16:00"}

# keyed by account_ref, the demo customer id. Only C2104 has a loan; the rest answer "no loan". The sample cannot check who
# asks: the platform gate (tier, call cap) is the only control, so this stays fixed demo data.
LOANS = {"C2104": {"outstanding_balance": "6400.00", "next_due_date": "2026-12-28", "instalment_amount": "250.00", "rate": "7.9", "status": "active"}}
NO_LOAN = {"outstanding_balance": "0.00", "next_due_date": "none", "instalment_amount": "0.00", "rate": "0.0", "status": "no loan"}
# keyed by order_ref. The upstream's own rule: it refuses a refund above REFUND_LIMIT, the number a refund_quote tool declares as route_above.
ORDERS = {"ORD-481": {"item": "mug", "status": "damaged", "amount": 140, "customer_name": "Ana Demo"},
          "ORD-482": {"item": "lamp", "status": "damaged", "amount": 60, "customer_name": "Ana Demo"}}
REFUND_LIMIT = 100
TOOLS = {"rate": "Exchange rate of a currency in USD.", "branch_hours": "Opening hours of a branch.",
         "loan_status": "A customer's loan: balance, next due date, instalment, rate and status.",
         "order_lookup": "An order: item, status and customer name.", "refund_quote": "The refund amount of an order.",
         "refund": "Refund an order. Refused when the order amount is above the limit."}
ACCOUNT_REFS =tuple(f"C21{n:02d}" for n in range(1, 9))


def answer(name: str, arguments: dict) -> dict:
    """KeyError for an unknown tool or value: the server answers it as a tool error."""
    if name == "rate":
        return {"currency": arguments["currency"], "rate": RATES[arguments["currency"]]}
    if name == "branch_hours":
        return {"branch": arguments["branch"], "hours": HOURS[arguments["branch"]]}
    if name == "loan_status":
        ref = arguments["account_ref"]
        if ref not in ACCOUNT_REFS:
            raise KeyError(ref)
        return {"account_ref": ref, **LOANS.get(ref, NO_LOAN)}
    if name in ("order_lookup", "refund_quote", "refund"):
        order = ORDERS[arguments["order_ref"]]
        if name == "order_lookup":
            return {k: order[k] for k in ("item", "status", "customer_name")}
        if name == "refund_quote":
            return {"amount": order["amount"]}
        if order["amount"] > REFUND_LIMIT:
            raise ValueError("refund refused: over the limit")
        return {"refund_id": "RF-" + arguments["order_ref"][4:], "state": "refunded"}
    raise KeyError(name)


def create_app() -> Starlette:
    server = Server("synapse-sample")

    @server.list_tools()
    async def list_tools() -> list[Tool]:
        return [Tool(name=n, description=d, inputSchema={"type": "object"}) for n, d in TOOLS.items()]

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
    configure_logging()
    # loopback by default; the container sets MCP_SAMPLE_HOST and joins only the internal `apps` network
    serve(create_app(), host=os.environ.get("MCP_SAMPLE_HOST", "127.0.0.1"), port=int(os.environ.get("MCP_SAMPLE_PORT", "8823")))
