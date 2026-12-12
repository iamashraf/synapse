"""The MCP server end to end in one process: worker client -> MCP server -> call-state tool-check -> the demo apps.
Call-state decides, the server runs only the pinned operation, a read retries once without a second check, a write runs
only confirmed arguments, once, and is never retried."""
import httpx
import pytest

from session_harness import lost_card_harness
from synapse.callstate import flowstate
from synapse.crm.app import create_app as crm_app
from synapse.delivery.app import create_app as delivery_app
from synapse.mcpserver.app import Runner, create_app
from synapse.workers.mcp_tools import mcp_call
from tests.peer import Peer

PROFILE = {"name": "crm_profile", "impl": "crm_profile", "backend": "http", "title": "Customer profile",
           "config": {"min_tier": "voice_verified", "max_calls": 3},
           "http": {"app": "crm", "method": "GET", "path": "/customers/{customer_id}/profile",
                    "result": [{"name": "name", "type": "string"}, {"name": "segment", "type": "string"}]}}
TRACK = {"name": "delivery_track", "impl": "delivery_track", "backend": "http", "title": "Track the replacement card",
         "config": {"min_tier": "voice_verified", "max_calls": 3},
         "http": {"app": "delivery", "method": "GET", "path": "/customers/{customer_id}/delivery",
                  "result": [{"name": "status", "type": "string"}, {"name": "expected_date", "type": "string"}]}}
ADDRESS = {"name": "delivery_change_address", "impl": "delivery_change_address", "backend": "http", "title": "Change the delivery address",
           "config": {"min_tier": "strong_verified", "max_calls": 2},
           "http": {"app": "delivery", "method": "PUT", "path": "/customers/{customer_id}/delivery/address",
                    "params": [{"name": "address", "type": "string", "max_length": 100}],
                    "result": [{"name": "address", "type": "string"}], "read_back": "I'll send the card to {address}. Shall I go ahead?"}}


class Flaky(httpx.AsyncBaseTransport):
    """The apps, failing the first `fail` requests with `error`; counts every request."""

    def __init__(self, apps, fail=0, error=httpx.ConnectError):
        self.apps, self.fail, self.error, self.seen = apps, fail, error, 0

    async def handle_async_request(self, request):
        self.seen += 1
        if self.seen <= self.fail:
            raise self.error("down", request=request)
        return await self.apps[request.url.host].handle_async_request(request)


@pytest.fixture
def env(tmp_path, monkeypatch):
    h = lost_card_harness(tmp_path)
    call = h.app.state.calls[h.call_id]
    rec = call["flow"]["studio"]["agents"][call["record"].active]
    for t in (PROFILE, TRACK, ADDRESS):
        rec["tools"][t["name"]] = t
        rec.setdefault("tool_versions", {})[t["name"]] = "v001"
    real = flowstate.step_info
    monkeypatch.setattr(flowstate, "step_info", lambda p: {**real(p), "type": "agent", "tools": [PROFILE["name"], TRACK["name"], ADDRESS["name"]]})
    apps = {"crm": httpx.ASGITransport(crm_app(tmp_path / "crm.db")), "delivery": httpx.ASGITransport(delivery_app(tmp_path / "delivery.db"))}
    flaky = Flaky(apps)
    callstate = httpx.AsyncClient(transport=httpx.ASGITransport(Peer(h.app, "mcp")), base_url="http://localhost:8800")
    runner = Runner(callstate, {"crm": "http://crm", "delivery": "http://delivery"}, httpx.AsyncClient(transport=flaky))

    async def call(tool, arguments, call_id=h.call_id):
        app = create_app(runner)  # one server per request: its session manager runs once
        async with app.router.lifespan_context(app):
            return await mcp_call(call_id, tool, arguments, url="http://mcp/mcp/", transport=httpx.ASGITransport(Peer(app, "agent")))

    e = type("Env", (), {})()
    e.h, e.rec, e.flaky = h, rec, flaky
    e.run = lambda tool, arguments, **kw: h.runner.run(call(tool, arguments, **kw))
    e.used = lambda tool: h.app.state.calls[h.call_id].get("tool_calls", {}).get(tool, 0)
    e.events = lambda: [r for r in h.audit() if r["action"] == "tool.event"]
    e.client = h._real_client
    return e


def test_a_read_returns_only_the_declared_fields_of_the_callers_own_record(env):
    assert env.run("crm_profile", {"version": "v001", "args": {}}) == {"ok": True, "result": {"name": "Marta Lindqvist", "segment": "premier"}}
    assert env.run("delivery_track", {"version": "v001", "args": {}}) == {"ok": True, "result": {"status": "in_transit", "expected_date": "2026-12-10"}}
    ev = env.events()[-1]
    assert (ev["reason"], ev["tool_version"], ev["tool_outcome"]) == ("delivery_track", "v001", "ok") and "result" not in ev


def test_a_read_retries_once_and_is_counted_once(env):
    env.flaky.fail = 1
    assert env.run("crm_profile", {"version": "v001", "args": {}})["ok"]
    assert env.flaky.seen == 2 and env.used("crm_profile") == 1


def test_a_read_that_fails_twice_is_unavailable_and_counted_once(env):
    env.flaky.fail = 2
    assert env.run("crm_profile", {"version": "v001", "args": {}}) == {"ok": False, "outcome": "unavailable"}
    assert env.used("crm_profile") == 1
    assert env.events()[-1]["tool_outcome"] == "unavailable"


def test_call_state_refuses_and_nothing_reaches_the_app(env):
    assert env.run("crm_profile", {"version": "v002", "args": {}}) == {"ok": False, "outcome": "refused", "reason": "wrong version"}
    assert env.run("crm_tickets", {"version": "v001", "args": {}})["reason"] == "not granted"
    assert env.flaky.seen == 0


def test_a_bad_call_id_or_argument_shape_is_refused_before_call_state(env):
    assert env.run("crm_profile", {"version": "v001", "args": {}}, call_id="../x") == {"ok": False, "outcome": "bad_params"}
    assert env.run("crm_profile", {"version": "v001", "args": "x"}) == {"ok": False, "outcome": "bad_params"}
    assert env.run("crm_profile", {"version": "v001", "args": {"extra": "x"}}) == {"ok": False, "outcome": "bad_params"}
    assert env.flaky.seen == 0


def test_the_rate_limit_is_per_call_and_tool(env):
    env.rec["tools"]["crm_profile"] = {**PROFILE, "config": {"min_tier": "voice_verified", "max_calls": 20}}
    outs = [env.run("crm_profile", {"version": "v001", "args": {}})["ok"] for _ in range(6)]
    assert outs == [True] * 5 + [False]


def strong(env):
    env.h.app.state.calls[env.h.call_id]["record"].tier = "strong_verified"


def confirmed(env, address="1 New Street, Leeds"):
    run = env.h.runner.run
    pending = run(env.client.tool_write("delivery_change_address", "v001", {"address": address}))["pending"]
    assert run(env.client.tool_confirm(pending)) == {"confirmed": True}
    return pending


def test_a_write_runs_only_the_confirmed_arguments_once(env):
    strong(env)
    assert env.run("delivery_change_address", {"version": "v001", "args": {"address": "9 Model Lane"}})["reason"] == "not confirmed"
    pending = confirmed(env)
    run_args = {"version": "v001", "args": {"address": "9 Model Lane"}, "pending": pending}  # a changed argument is not used
    assert env.run("delivery_change_address", run_args) == {"ok": True, "result": {"address": "1 New Street, Leeds"}}
    assert env.run("delivery_change_address", run_args)["reason"] == "not confirmed"
    assert env.flaky.seen == 1


def test_a_write_needs_a_strong_caller(env):
    env.h.app.state.calls[env.h.call_id]["record"].tier = "voice_verified"
    assert env.h.runner.run(env.client.tool_write("delivery_change_address", "v001", {"address": "1 New Street"})) == {"refused": "tier too low"}


@pytest.mark.parametrize("error, outcome", [(httpx.ReadTimeout, "unknown"), (httpx.ConnectError, "unavailable")])
def test_a_write_is_never_retried_and_a_lost_one_is_unknown(env, error, outcome):
    strong(env)
    pending = confirmed(env)
    env.flaky.fail, env.flaky.error = 1, error
    assert env.run("delivery_change_address", {"version": "v001", "args": {}, "pending": pending}) == {"ok": False, "outcome": outcome}
    assert env.flaky.seen == 1
    assert env.events()[-1]["tool_outcome"] == outcome


def test_the_apps_no_is_a_failed_write(env):
    strong(env)
    env.h.app.state.calls[env.h.call_id]["customer_id"] = "C1002"  # C1002's card is delivered: the app refuses the change
    pending = confirmed(env)
    assert env.run("delivery_change_address", {"version": "v001", "args": {}, "pending": pending}) == {"ok": False, "outcome": "failed", "status": 409}


def test_the_route_policy_covers_every_route_and_only_agents_reach_tools():
    from synapse.tls import policies
    from synapse.tls.asgi import check_policy
    check_policy(create_app(Runner(httpx.AsyncClient(), {}, httpx.AsyncClient())), policies.MCP)
    assert policies.MCP["MOUNT /mcp"] == frozenset({"agent"})


PAST = {"name": "crm_past_calls", "impl": "crm_past_calls", "backend": "http", "title": "Past calls", "config": {"min_tier": "voice_verified", "max_calls": 3},
        "http": {"app": "crm", "method": "GET", "path": "/customers/{customer_id}/past-calls", "items": "calls",
                 "result": [{"name": "date", "type": "string"}, {"name": "reason", "type": "string"}, {"name": "outcome", "type": "string"}]}}
TICKETS = {"name": "crm_tickets", "impl": "crm_tickets", "backend": "http", "title": "Tickets", "config": {"min_tier": "voice_verified", "max_calls": 3},
           "http": {"app": "crm", "method": "GET", "path": "/customers/{customer_id}/tickets", "items": "tickets",
                    "result": [{"name": "id", "type": "integer"}, {"name": "topic", "type": "string"}, {"name": "status", "type": "string"}]}}
OPEN = {"name": "crm_open_ticket", "impl": "crm_open_ticket", "backend": "http", "title": "Open a ticket", "config": {"min_tier": "voice_verified", "max_calls": 2},
        "http": {"app": "crm", "method": "POST", "path": "/customers/{customer_id}/tickets",
                 "params": [{"name": "topic", "type": "enum", "choices": ["card", "delivery", "payment", "account", "other"]},
                            {"name": "note", "type": "string", "max_length": 100}],
                 "result": [{"name": "id", "type": "integer"}, {"name": "topic", "type": "string"}, {"name": "status", "type": "string"}],
                 "read_back": "I'll open a {topic} ticket: {note}. Shall I go ahead?"}}


def test_every_spec_operation_runs_against_the_real_apps(env, monkeypatch):
    from synapse.studio.blocks.tool import ToolDef, validate_tool
    for t in (PROFILE, TRACK, ADDRESS, PAST, TICKETS, OPEN):
        assert validate_tool(ToolDef.model_validate(t)) == [], t["name"]
    for t in (PAST, TICKETS, OPEN):
        env.rec["tools"][t["name"]] = t
        env.rec["tool_versions"][t["name"]] = "v001"
    real = flowstate.step_info
    monkeypatch.setattr(flowstate, "step_info", lambda p: {**real(p), "type": "agent", "tools": ["crm_past_calls", "crm_tickets", "crm_open_ticket"]})
    calls = env.run("crm_past_calls", {"version": "v001", "args": {}})["result"]["calls"]
    assert len(calls) == 5 and set(calls[0]) == {"date", "reason", "outcome"}
    assert env.run("crm_tickets", {"version": "v001", "args": {}})["result"]["tickets"][0] == {"id": 2, "topic": "delivery", "status": "open"}
    run = env.h.runner.run
    pending = run(env.client.tool_write("crm_open_ticket", "v001", {"topic": "card", "note": "lost again"}))["pending"]
    run(env.client.tool_confirm(pending))
    out = env.run("crm_open_ticket", {"version": "v001", "args": {}, "pending": pending})
    assert out["ok"] and out["result"]["topic"] == "card" and out["result"]["status"] == "open"


def test_a_read_param_not_in_the_path_goes_as_the_query(env):
    seen = []

    class Spy(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request):
            seen.append(str(request.url))
            return httpx.Response(200, json={"name": "x", "segment": "y"})
    env.rec["tools"]["crm_profile"] = {**PROFILE, "http": {**PROFILE["http"], "params": [{"name": "since", "type": "string", "pattern": "[0-9-]{10}"}]}}
    env.flaky.apps["crm"] = Spy()
    assert env.run("crm_profile", {"version": "v001", "args": {"since": "2026-11-01"}})["ok"]
    assert seen == ["http://crm/customers/C1001/profile?since=2026-11-01"]


def test_a_read_retry_waits_before_asking_again(env, monkeypatch):
    import time
    monkeypatch.setattr("synapse.mcpserver.app.RETRY_DELAY_S", 0.3)
    env.flaky.fail = 1
    t = time.monotonic()
    assert env.run("crm_profile", {"version": "v001", "args": {}})["ok"]
    assert time.monotonic() - t >= 0.3


def test_a_403_that_is_not_json_is_still_a_refusal():
    import asyncio

    class Html403(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request):
            return httpx.Response(403, text="<html>forbidden</html>")
    runner = Runner(httpx.AsyncClient(transport=Html403(), base_url="http://cs"), {}, httpx.AsyncClient())
    out = asyncio.run(runner.call("c1", "crm_profile", {"version": "v001", "args": {}}))
    assert out == {"ok": False, "outcome": "refused", "reason": ""}


def test_shape_drops_control_characters_but_keeps_newline_and_tab():
    from synapse.mcpserver.app import shape
    from synapse.studio.blocks.tool import HttpSpec
    spec = HttpSpec.model_validate(PROFILE["http"])
    assert shape(spec, {"name": "a\x00b\x1b[31m\tc\nd\x9f", "segment": "x"}) == {"name": "ab[31m\tc\nd", "segment": "x"}


def test_a_malformed_upstream_entry_stops_the_start():
    from synapse.mcpserver.__main__ import sources
    assert sources({"MCP_UPSTREAMS": " a = http://h/mcp/ , b=http://i/mcp/ "})[1] == {"a": "http://h/mcp/", "b": "http://i/mcp/"}
    with pytest.raises(ValueError):
        sources({"MCP_UPSTREAMS": "a=http://h/mcp/,oops"})
