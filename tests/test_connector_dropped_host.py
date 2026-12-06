"""A connector host (or the egress proxy) that drops the connection without a reply is an outage: tool_unavailable, retried
for a read, counted by the breaker, and never reported "ok". Driven through the real egress proxy and ConnectorRuntime."""
import asyncio
import json
import socket
import struct
import time

import pytest

from synapse.callstate.breaker import Breaker
from synapse.console.tools_api import load_connectors
from synapse.egress.proxy import Policy, open_servers
from synapse.workers import lines
from synapse.workers.connector_tools import ConnectorRuntime

HOST = "crm.example.com"


class Audit:
    def __init__(self):
        self.rows = []

    def write(self, actor, action, resource, outcome, call_id=None, reason=None):
        self.rows.append((outcome, reason))


class Client:
    def __init__(self):
        self.results = []

    async def connector_call(self, tool, need, req):
        return {"ok": True}

    async def connector_result(self, tool, outcome, req):
        self.results.append(outcome)


class BreakerClient:
    """The gate and the report wired to one real Breaker, as call-state's connector_call / connector_result use it."""
    def __init__(self, b, call):
        self.b, self.call = b, call

    async def connector_call(self, tool, need, req):
        return {"ok": True} if self.b.allow("connector:crm", self.call, req) else {"refused": "breaker open"}

    async def connector_result(self, tool, outcome, req):
        self.b.record("connector:crm", self.call, outcome == "ok", outcome == "cancelled", req)


CUT = b"HTTP/1.1 200 OK\r\nContent-Type: appl"  # the host died mid-head: some bytes, no end of head


def dropping_host(mode, hits):
    async def host(r, w):
        hits.append(1)
        await r.readline()
        if mode in ("cut", "malformed"):
            w.write(CUT if mode == "cut" else b"NOT HTTP\r\n\r\n{}")  # malformed: a whole reply, just not HTTP
            await w.drain()
        if mode == "reset":  # an abortive close: RST
            w.get_extra_info("socket").setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
        w.close()  # otherwise an orderly close with no reply bytes
    return host


def runtime(tmp_path, port, proxy_port, client, audit=None):
    f = tmp_path / "c.json"
    f.write_text(json.dumps({"connectors": [{"id": "crm", "host": HOST, "port": port, "scheme": "http", "path": "/c/{cid}",
                                             "params": {"cid": {"pattern": "C[0-9]{4}", "description": "The customer id."}}, "timeout": 2,
                                             "description": "A customer's CRM record summary, by customer id."}]}))
    export = tmp_path / "e.json"
    export.write_text(json.dumps({"exported_at": time.time(), "tools": [{"name": "lookup_crm", "state": "active", "connector": "crm"}]}))
    return ConnectorRuntime(str(export), load_connectors(f), ("127.0.0.1", proxy_port), audit or Audit(), client=client)


async def via_proxy(tmp_path, mode, calls):
    """`calls` runs against a runtime factory; the host drops every connection the proxy opens to it."""
    hits = []
    srv = await asyncio.start_server(dropping_host(mode, hits), "127.0.0.1", 0)
    port = srv.sockets[0].getsockname()[1]

    async def local(h, p):
        return "127.0.0.1"
    proxy = (await open_servers(Policy(frozenset({(HOST, port)})), "127.0.0.1", 0, resolver=local))[0]
    try:
        out = await calls(lambda client, audit=None: runtime(tmp_path, port, proxy.sockets[0].getsockname()[1], client, audit))
    finally:
        proxy.close()
        srv.close()
    return hits, out


@pytest.mark.parametrize("mode", ["reset", "close", "cut"])
def test_a_host_that_drops_the_connection_is_unavailable_retried_and_reported_unavailable(tmp_path, mode):
    client, audit = Client(), Audit()

    async def calls(make):
        rt = make(client, audit)
        said = await rt.call("lookup_crm", "c1", {"cid": "C1001"})
        await asyncio.gather(*rt.reports)
        return said
    hits, said = asyncio.run(via_proxy(tmp_path, mode, calls))
    assert said == lines.TOOL_UNAVAILABLE
    assert hits == [1, 1]  # a read: tried again once (the connector's default retries)
    assert audit.rows == [("error", "tool_unavailable")]
    assert client.results == ["unavailable"]


@pytest.mark.parametrize("mode", ["reset", "close", "cut"])
def test_a_host_that_keeps_dropping_opens_the_breaker(tmp_path, mode):
    b = Breaker()

    async def calls(make):
        for i in range(6):  # two callers hitting the same down host
            rt = make(BreakerClient(b, "ab"[i % 2]))
            await rt.call("lookup_crm", "ab"[i % 2], {"cid": "C1001"})
            await asyncio.gather(*rt.reports)
    asyncio.run(via_proxy(tmp_path, mode, calls))
    assert b.state("connector:crm") == "open"


def test_a_proxy_that_closes_before_answering_connect_is_unavailable(tmp_path):
    hits = []

    async def proxy(r, w):
        hits.append(1)
        await r.readline()
        w.close()  # no CONNECT reply at all: the reader sees an IncompleteReadError

    async def go():
        srv = await asyncio.start_server(proxy, "127.0.0.1", 0)
        client = Client()
        rt = runtime(tmp_path, 80, srv.sockets[0].getsockname()[1], client)
        try:
            said = await rt.call("lookup_crm", "c1", {"cid": "C1001"})
            await asyncio.gather(*rt.reports)
        finally:
            srv.close()
        return said, client.results
    said, results = asyncio.run(go())
    assert said == lines.TOOL_UNAVAILABLE and hits == [1, 1] and results == ["unavailable"]


def test_a_complete_but_malformed_reply_is_a_host_answer_not_an_outage(tmp_path):
    client, audit = Client(), Audit()

    async def calls(make):
        rt = make(client, audit)
        said = await rt.call("lookup_crm", "c1", {"cid": "C1001"})
        await asyncio.gather(*rt.reports)
        return said
    hits, said = asyncio.run(via_proxy(tmp_path, "malformed", calls))
    assert said == lines.TOOL_UNAVAILABLE and hits == [1]  # never retried
    assert audit.rows == [("error", "tool_failed")] and client.results == ["ok"]  # the host answered: not counted
