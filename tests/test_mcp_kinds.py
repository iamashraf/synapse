"""MCP slice 7: tool kinds beyond http. sql runs the owner's one named statement with bound parameters (the customer id
from call-state, never the model, and never model-written SQL); system runs one op from a closed list; mcp calls a tool on
a configured third-party MCP server with the checked arguments only, never the customer. Each goes through tool-check
first, and a write runs only the arguments the caller confirmed, once."""
import httpx
import pytest
from mcp.server.lowlevel import Server
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from starlette.applications import Starlette
from starlette.routing import Mount

from session_harness import lost_card_harness
from synapse.callstate import flowstate
from synapse.crm.app import create_app as crm_app
from synapse.mcpserver.app import Runner, create_app
from synapse.studio.blocks.tool import ToolDef, spec_of, validate_tool
from synapse.workers.mcp_tools import mcp_call
from tests.peer import Peer

CFG = {"min_tier": "voice_verified", "max_calls": 3}
SQL_READ = {"name": "crm_name_sql", "impl": "crm_name_sql", "backend": "sql", "title": "Customer name", "config": CFG,
            "sql": {"db": "crm", "query": "SELECT name, segment FROM customers WHERE id = :customer_id",
                    "result": [{"name": "name", "type": "string"}, {"name": "segment", "type": "string"}]}}
SQL_WRITE = {"name": "crm_channel_sql", "impl": "crm_channel_sql", "backend": "sql", "title": "Change preferred channel",
             "config": {"min_tier": "strong_verified", "max_calls": 2},
             "sql": {"db": "crm", "query": "UPDATE customers SET preferred_channel = :channel WHERE id = :customer_id RETURNING preferred_channel",
                     "params": [{"name": "channel", "type": "enum", "choices": ["phone", "sms", "email"]}],
                     "result": [{"name": "preferred_channel", "type": "string"}], "read_back": "I'll contact you by {channel} from now on. Shall I?"}}
NOW = {"name": "clock", "impl": "clock", "backend": "system", "title": "Today's date", "config": {"min_tier": "unverified", "max_calls": 3},
       "system": {"op": "now", "result": [{"name": "date", "type": "string"}, {"name": "weekday", "type": "string"}]}}
FX = {"name": "fx_rate", "impl": "fx_rate", "backend": "mcp", "title": "Exchange rate", "config": {"min_tier": "unverified", "max_calls": 3},
      "mcp": {"server": "fx", "tool": "rate", "write": False,
              "params": [{"name": "currency", "type": "string", "pattern": "[A-Z]{3}", "max_length": 3}],
              "result": [{"name": "rate", "type": "string"}]}}


def td(body, **change):
    kind = body["backend"]
    return ToolDef.model_validate({**body, kind: {**body[kind], **change}})


def codes(t):
    return [i.code for i in validate_tool(t)]


def test_the_spec_tools_are_valid():
    for t in (SQL_READ, SQL_WRITE, NOW, FX):
        assert codes(ToolDef.model_validate(t)) == [], t["name"]


@pytest.mark.parametrize("query", [
    "SELECT name FROM customers WHERE id = :customer_id; DROP TABLE customers",  # one statement only
    "SELECT name FROM customers WHERE id = :customer_id -- x",
    "SELECT name FROM customers WHERE id = ?",  # named parameters only
    "SELECT name FROM customers",  # every statement is bound to the caller's own record
    "DELETE FROM customers WHERE id = :customer_id",
    "SELECT name FROM customers WHERE id = :customer_id AND x = :other",  # not a declared param
    "ATTACH 'x' AS y",
])
def test_an_sql_statement_outside_the_rules_is_refused(query):
    assert "sql_invalid" in codes(td(SQL_READ, query=query))


def test_a_declared_param_the_statement_never_uses_is_refused():
    assert "sql_invalid" in codes(td(SQL_READ, params=[{"name": "since", "type": "string"}]))


def test_kinds_keep_the_tier_and_read_back_rules():
    assert "tier_below_data" in codes(ToolDef.model_validate({**SQL_READ, "config": {**CFG, "min_tier": "unverified"}}))
    assert "write_needs_read_back" in codes(td(SQL_WRITE, read_back=""))
    assert "write_needs_read_back" in codes(td(FX, write=True))
    assert "tier_below_data" in codes(td(FX, write=True, read_back="Shall I?"))
    assert "customer_param" in codes(td(FX, params=[{"name": "customer_ref", "type": "string"}]))
    assert "param_invalid" in codes(td(NOW, params=[{"name": "zone", "type": "string"}]))
    assert "http_body" in codes(ToolDef.model_validate({**NOW, "backend": "sql"}))
    assert spec_of(ToolDef.model_validate(SQL_WRITE)).writes and not spec_of(ToolDef.model_validate(SQL_READ)).writes
    assert spec_of(ToolDef.model_validate(SQL_READ)).own and not spec_of(ToolDef.model_validate(FX)).own


def test_a_system_tool_may_name_only_results_its_op_gives():
    from synapse.mcpserver.app import run_system
    from synapse.studio.blocks.tool import SYSTEM_RESULTS
    assert set(run_system(ToolDef.model_validate(NOW).system)) == SYSTEM_RESULTS["now"]
    assert "result_unknown" not in codes(td(NOW, result=[{"name": "time", "type": "string"}]))
    assert "result_unknown" in codes(td(NOW, result=[{"name": "now", "type": "string"}]))


def test_existing_bodies_dump_as_before():
    from synapse.studio.blocks.tool import builtin_tooldefs
    assert set(next(iter(builtin_tooldefs().values())).model_dump()) == {"name", "impl", "title", "note", "config"}
    http = {"name": "x", "impl": "x", "backend": "http", "title": "x", "config": CFG,
            "http": {"app": "crm", "method": "GET", "path": "/customers/{customer_id}/profile", "result": [{"name": "name", "type": "string"}]}}
    assert set(ToolDef.model_validate(http).model_dump()) == {"name", "impl", "title", "note", "config", "backend", "http"}
    assert set(ToolDef.model_validate(NOW).model_dump()) == {"name", "impl", "title", "note", "config", "backend", "system"}


def fx_server(seen):
    server = Server("fx")

    @server.call_tool(validate_input=False)
    async def call_tool(name, arguments):
        seen.append((name, arguments, server.request_context.request.headers.get("x-synapse-call")))
        return {"rate": "1.17", "provider_secret": "s3cret"}
    manager = StreamableHTTPSessionManager(app=server, stateless=True, json_response=True)
    return Starlette(routes=[Mount("/mcp", app=manager.handle_request)]), manager


class Upstream(httpx.AsyncBaseTransport):
    def __init__(self):
        self.seen = []

    async def handle_async_request(self, request):
        app, manager = fx_server(self.seen)
        async with manager.run():
            resp = await httpx.ASGITransport(app).handle_async_request(request)
            content = await resp.aread()
        return httpx.Response(resp.status_code, headers=resp.headers, content=content, request=request)


@pytest.fixture
def env(tmp_path, monkeypatch):
    h = lost_card_harness(tmp_path)
    call = h.app.state.calls[h.call_id]
    rec = call["flow"]["studio"]["agents"][call["record"].active]
    for t in (SQL_READ, SQL_WRITE, NOW, FX):
        rec["tools"][t["name"]] = t
        rec.setdefault("tool_versions", {})[t["name"]] = "v001"
    real = flowstate.step_info
    monkeypatch.setattr(flowstate, "step_info", lambda p: {**real(p), "type": "agent", "tools": [t["name"] for t in (SQL_READ, SQL_WRITE, NOW, FX)]})
    crm_app(tmp_path / "crm.db")  # seeds the CRM's file
    upstream = Upstream()
    callstate = httpx.AsyncClient(transport=httpx.ASGITransport(Peer(h.app, "mcp")), base_url="http://localhost:8800")
    runner = Runner(callstate, {}, httpx.AsyncClient(), dbs={"crm": str(tmp_path / "crm.db")}, upstreams={"fx": "http://fx/mcp/"},
                    upstream_transport=upstream)

    async def call(tool, arguments):
        app = create_app(runner)
        async with app.router.lifespan_context(app):
            return await mcp_call(h.call_id, tool, arguments, url="http://mcp/mcp/", transport=httpx.ASGITransport(Peer(app, "agent")))

    e = type("Env", (), {})()
    e.h, e.rec, e.upstream, e.runner, e.tmp = h, rec, upstream, runner, tmp_path
    e.run = lambda tool, arguments: h.runner.run(call(tool, arguments))
    e.client = h._real_client
    e.events = lambda: [(r["reason"], r["tool_outcome"]) for r in h.audit() if r["action"] == "tool.event"]
    return e


def test_sql_reads_the_callers_own_record_with_the_customer_from_call_state(env):
    assert env.run("crm_name_sql", {"version": "v001", "args": {}}) == {"ok": True, "result": {"name": "Marta Lindqvist", "segment": "premier"}}
    env.h.app.state.calls[env.h.call_id]["customer_id"] = "C1002"
    assert env.run("crm_name_sql", {"version": "v001", "args": {}})["result"]["name"] == "Daniel Osei"
    assert env.events()[-1] == ("crm_name_sql", "ok")


def test_sql_write_runs_only_the_confirmed_arguments_once(env):
    import sqlite3
    env.h.app.state.calls[env.h.call_id]["record"].tier = "strong_verified"
    run = env.h.runner.run
    assert env.run("crm_channel_sql", {"version": "v001", "args": {"channel": "email"}})["reason"] == "not confirmed"
    pending = run(env.client.tool_write("crm_channel_sql", "v001", {"channel": "sms"}))["pending"]
    assert run(env.client.tool_confirm(pending)) == {"confirmed": True}
    args = {"version": "v001", "args": {"channel": "email"}, "pending": pending}
    assert env.run("crm_channel_sql", args) == {"ok": True, "result": {"preferred_channel": "sms"}}
    assert env.run("crm_channel_sql", args)["reason"] == "not confirmed"
    rows = sqlite3.connect(env.tmp / "crm.db").execute("SELECT id, preferred_channel FROM customers WHERE id IN ('C1001','C1002')").fetchall()
    assert rows == [("C1001", "sms"), ("C1002", "sms")]  # only the caller's row changed (C1002 was sms already)


def test_sql_write_needs_a_strong_caller(env):
    env.h.app.state.calls[env.h.call_id]["record"].tier = "voice_verified"
    assert env.h.runner.run(env.client.tool_write("crm_channel_sql", "v001", {"channel": "sms"})) == {"refused": "tier too low"}


def test_a_read_statement_cannot_write(env):
    env.rec["tools"]["crm_name_sql"] = {**SQL_READ, "sql": {**SQL_READ["sql"], "query": "SELECT name, segment FROM customers WHERE id = :customer_id"}}
    env.runner.dbs["crm"] = str(env.tmp / "missing.db")  # read-only mode never creates a file
    assert env.run("crm_name_sql", {"version": "v001", "args": {}}) == {"ok": False, "outcome": "failed"}
    assert not (env.tmp / "missing.db").exists()


def test_system_now_needs_no_customer(env):
    env.h.app.state.calls[env.h.call_id]["record"].tier = "unverified"
    out = env.run("clock", {"version": "v001", "args": {}})
    assert out["ok"] and set(out["result"]) == {"date", "weekday"}


def test_a_third_party_tool_gets_the_checked_arguments_only_and_returns_declared_fields(env):
    assert env.run("fx_rate", {"version": "v001", "args": {"currency": "EUR"}}) == {"ok": True, "result": {"rate": "1.17"}}
    assert env.upstream.seen == [("rate", {"currency": "EUR"}, None)]  # no customer, no call id upstream
    assert env.run("fx_rate", {"version": "v001", "args": {"currency": "eur; x"}}) == {"ok": False, "outcome": "bad_params"}
    assert len(env.upstream.seen) == 1


def test_an_unconfigured_upstream_or_db_is_a_failed_call(env):
    env.runner.upstreams.clear()
    env.runner.dbs.clear()
    assert env.run("fx_rate", {"version": "v001", "args": {"currency": "EUR"}}) == {"ok": False, "outcome": "failed"}
    assert env.run("crm_name_sql", {"version": "v001", "args": {}}) == {"ok": False, "outcome": "failed"}


def test_an_upstream_write_with_no_usable_answer_is_unknown(env, monkeypatch):
    from synapse.mcpserver import app as server
    from synapse.mcpserver.client import McpError
    from synapse.studio.blocks.tool import McpSpec

    async def broken(*a, **kw):
        raise McpError("no structured answer")
    monkeypatch.setattr(server, "call_tool", broken)
    spec = McpSpec.model_validate({**FX["mcp"], "write": True, "read_back": "Shall I?"})
    run = env.h.runner.run
    assert run(env.runner._other(spec, None, {"currency": "EUR"}, True)) == {"ok": False, "outcome": "unknown"}
    assert run(env.runner._other(spec, None, {"currency": "EUR"}, False)) == {"ok": False, "outcome": "failed"}


class Sample(httpx.AsyncBaseTransport):
    """The compose file's sample upstream, in process: a fresh app per request (its stateless manager runs once)."""

    async def handle_async_request(self, request):
        from synapse.mcpserver import sample
        app = sample.create_app()
        async with app.router.lifespan_context(app):
            resp = await httpx.ASGITransport(app).handle_async_request(request)
            content = await resp.aread()
        return httpx.Response(resp.status_code, headers=resp.headers, content=content, request=request)


def test_the_compose_demo_sources_answer_an_sql_and_an_mcp_tool(env):
    import yaml
    from pathlib import Path
    from synapse.mcpserver.__main__ import sources
    conf = yaml.safe_load((Path(__file__).resolve().parents[1] / "deploy/compose.mcp-apps.yaml").read_text())["services"]["mcp"]["environment"]
    mount = "/data/crm"  # the crm-data volume in the mcp service; here, the test's seeded CRM file
    env.runner.dbs, env.runner.upstreams = sources({**conf, "MCP_SQL_CRM": conf["MCP_SQL_CRM"].replace(mount, str(env.tmp))})
    env.runner.upstream_transport = Sample()
    env.rec["tools"]["fx_rate"] = {**FX, "mcp": {**FX["mcp"], "server": "sample"}}
    assert env.run("crm_name_sql", {"version": "v001", "args": {}}) == {"ok": True, "result": {"name": "Marta Lindqvist", "segment": "premier"}}
    assert env.run("fx_rate", {"version": "v001", "args": {"currency": "EUR"}}) == {"ok": True, "result": {"rate": "1.0850"}}
    assert env.run("fx_rate", {"version": "v001", "args": {"currency": "XYZ"}}) == {"ok": False, "outcome": "failed"}


def test_the_sample_upstream_serves_branch_hours():
    import asyncio
    from synapse.mcpserver.client import McpError, call_tool

    async def ask(tool, args):
        async with httpx.AsyncClient(transport=Sample()) as http:
            return await call_tool("http://mcp-sample/mcp/", tool, args, http)
    assert asyncio.run(ask("branch_hours", {"branch": "central"})) == {"branch": "central", "hours": "Mon-Fri 09:00-17:00, Sat 10:00-13:00"}
    with pytest.raises(McpError):
        asyncio.run(ask("transfer", {}))


LOAN = {"name": "loan_status", "impl": "loan_status", "backend": "mcp", "title": "Loan status", "config": {"min_tier": "voice_verified", "max_calls": 3},
        "mcp": {"server": "sample", "tool": "loan_status", "write": False,
                "params": [{"name": "account_ref", "type": "string", "pattern": "C21[0-9]{2}", "max_length": 5}],
                "result": [{"name": n, "type": "string"} for n in ("outstanding_balance", "next_due_date", "instalment_amount", "rate", "status")]}}


def test_an_admin_tool_on_the_sample_loan_status_validates():
    from synapse.studio.blocks.tool import ToolDef, validate_tool
    assert validate_tool(ToolDef.model_validate(LOAN)) == []


def test_the_sample_upstream_serves_loan_status():
    import asyncio
    from synapse.mcpserver.client import McpError, call_tool

    async def ask(args):
        async with httpx.AsyncClient(transport=Sample()) as http:
            return await call_tool("http://mcp-sample/mcp/", "loan_status", args, http)
    sade = asyncio.run(ask({"account_ref": "C2104"}))
    assert sade["outstanding_balance"] == "6400.00" and sade["next_due_date"] == "2026-12-28" and sade["status"] == "active"
    assert asyncio.run(ask({"account_ref": "C2101"}))["status"] == "no loan"
    with pytest.raises(McpError):
        asyncio.run(ask({"account_ref": "C9999"}))


def test_the_gateway_lists_each_upstream_with_its_tools_and_reachability():
    import asyncio

    class Down(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request):
            raise httpx.ConnectError("no")
    ups = {"sample": "https://user:pw@mcp-sample:8823/mcp/?key=1"}
    got = asyncio.run(Runner(None, {}, None, upstreams=ups, upstream_transport=Sample()).servers())
    assert [(s["name"], s["host"], s["reachable"]) for s in got] == [("sample", "mcp-sample:8823", True)]
    assert {t["name"] for t in got[0]["tools"]} == {"rate", "branch_hours", "loan_status", "order_lookup", "refund_quote", "refund"} and "pw" not in str(got) and "key" not in str(got)
    down = asyncio.run(Runner(None, {}, None, upstreams=ups, upstream_transport=Down()).servers())
    assert down[0]["reachable"] is False and down[0]["tools"] == []


def _order_tool(name, kind, tier, result, write=False, **extra):
    return {"name": name, "impl": name, "backend": "mcp", "title": name, "config": {"min_tier": tier, "max_calls": 3},
            "mcp": {"server": "sample", "tool": name, "write": write, "capabilities": ["write" if write else "read"],
                    "params": [{"name": "order_ref", "type": "string", "pattern": "ORD-[0-9]{4}", "max_length": 8}], "result": result, **extra}}


ORDER_TOOLS = {
    "order_lookup": _order_tool("order_lookup", "read", "unverified", [{"name": "item", "type": "string", "data_class": "public"},
                                {"name": "status", "type": "string", "data_class": "public"}, {"name": "customer_name", "type": "string", "data_class": "personal"}]),
    "refund_quote": _order_tool("refund_quote", "read", "unverified", [{"name": "amount", "type": "integer", "data_class": "personal", "route_above": 100}]),
    "refund": _order_tool("refund", "write", "voice_verified", [{"name": "refund_id", "type": "string", "data_class": "personal"},
                          {"name": "state", "type": "string", "data_class": "personal"}], write=True, read_back="Refund order {order_ref}?"),
}


def test_the_order_tools_validate_as_studio_tools():
    from synapse.studio.blocks.tool import ToolDef, validate_tool
    for body in ORDER_TOOLS.values():
        assert validate_tool(ToolDef.model_validate(body), new=True) == []


def test_the_sample_upstream_serves_orders_and_refuses_a_refund_over_the_limit():
    import asyncio
    from synapse.mcpserver.client import McpError, call_tool

    async def ask(tool, ref):
        async with httpx.AsyncClient(transport=Sample()) as http:
            return await call_tool("http://mcp-sample/mcp/", tool, {"order_ref": ref}, http)
    assert asyncio.run(ask("order_lookup", "ORD-4821")) == {"item": "mug", "status": "damaged", "customer_name": "Ana Demo"}
    assert asyncio.run(ask("refund_quote", "ORD-4821")) == {"amount": 140}
    assert asyncio.run(ask("refund_quote", "ORD-4822")) == {"amount": 60}
    assert asyncio.run(ask("refund", "ORD-4822")) == {"refund_id": "RF-4822", "state": "refunded"}
    for tool, ref in (("refund", "ORD-4821"), ("order_lookup", "ORD-9999"), ("refund", "ORD-9999")):
        with pytest.raises(McpError):
            asyncio.run(ask(tool, ref))


def test_a_refund_quote_over_the_limit_is_over_limit_and_a_refused_refund_is_unknown(env, monkeypatch):
    from synapse.callstate import flowstate
    real = flowstate.step_info
    monkeypatch.setattr(flowstate, "step_info", lambda p: {**real(p), "type": "agent", "tools": list(ORDER_TOOLS)})
    env.runner.upstreams, env.runner.upstream_transport = {"sample": "http://mcp-sample/mcp/"}, Sample()
    env.rec["tools"].update(ORDER_TOOLS)
    env.rec.setdefault("tool_versions", {}).update({n: "v001" for n in ORDER_TOOLS})
    assert env.run("refund_quote", {"version": "v001", "args": {"order_ref": "ORD-4821"}})["ok"]
    assert env.events()[-1][1] == "over_limit"
    assert env.run("refund_quote", {"version": "v001", "args": {"order_ref": "ORD-4822"}}) == {"ok": True, "result": {"amount": 60}}
    assert env.events()[-1][1] == "ok"
    env.h.app.state.calls[env.h.call_id]["record"].tier = "strong_verified"
    pending = env.h.runner.run(env.client.tool_write("refund", "v001", {"order_ref": "ORD-4821"}))["pending"]
    assert env.h.runner.run(env.client.tool_confirm(pending)) == {"confirmed": True}
    assert env.run("refund", {"version": "v001", "args": {"order_ref": "ORD-4821"}, "pending": pending}) == {"ok": False, "outcome": "unknown"}
