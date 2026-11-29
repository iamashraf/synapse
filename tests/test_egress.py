"""The egress proxy: default deny, exact host and port, public addresses only, bounded."""

import asyncio
import json
import logging
import socket
from contextlib import asynccontextmanager

import pytest

from synapse.egress import proxy
from synapse.egress.proxy import Policy, handle, open_servers, parse_connect, resolve_public

NAME = "api.anthropic.com"


def run(coro):
    return asyncio.run(asyncio.wait_for(coro, 20))


class Echo:
    """A loopback upstream that echoes bytes and counts connections."""

    def __init__(self):
        self.conns = 0
        self.port = 0

    async def _serve(self, reader, writer):
        self.conns += 1
        try:
            while data := await reader.read(65536):
                writer.write(data)
                await writer.drain()
        except OSError:
            pass
        writer.close()

    @asynccontextmanager
    async def up(self):
        server = await asyncio.start_server(self._serve, "127.0.0.1", 0)
        self.port = server.sockets[0].getsockname()[1]
        try:
            yield self
        finally:
            server.close()


class Resolver:
    def __init__(self, addr="127.0.0.1"):
        self.addr, self.calls = addr, []

    async def __call__(self, host, port):
        self.calls.append((host, port))
        return self.addr


@asynccontextmanager
async def running(policy, **kw):
    servers = await open_servers(policy, "127.0.0.1", 0, **kw)
    try:
        yield [s.sockets[0].getsockname()[1] for s in servers]
    finally:
        for s in servers:
            s.close()


async def exchange(port, data, *, wait=5.0):
    """Send raw bytes, read until the proxy closes. Returns everything received."""
    r, w = await asyncio.open_connection("127.0.0.1", port)
    w.write(data)
    out = await asyncio.wait_for(r.read(-1), wait)
    w.close()
    return out


def status(resp):
    return int(resp.split(b" ", 2)[1]) if resp else 0


def connect_req(target, extra=b""):
    return b"CONNECT " + target + b" HTTP/1.1\r\nHost: x\r\n" + extra + b"\r\n"


# --- parse_connect -------------------------------------------------------


def test_parse_connect_accepts_and_lowercases():
    assert parse_connect(b"CONNECT API.Anthropic.COM:443 HTTP/1.1") == (NAME, 443)
    assert parse_connect(b"CONNECT a-b.c1:65535 HTTP/1.0") == ("a-b.c1", 65535)


@pytest.mark.parametrize(
    "line",
    [
        b"CONNECT 127.0.0.1:443 HTTP/1.1",
        b"CONNECT [::1]:443 HTTP/1.1",
        b"CONNECT 0x7f.1:443 HTTP/1.1",
        b"CONNECT 0177.0.0.1:443 HTTP/1.1",
        b"CONNECT 2130706433:443 HTTP/1.1",
        b"CONNECT 127.1:443 HTTP/1.1",
        b"CONNECT api.anthropic.com.:443 HTTP/1.1",
        b"CONNECT a@b.example:443 HTTP/1.1",
        b"CONNECT a..b:443 HTTP/1.1",
        b"CONNECT -a.example:443 HTTP/1.1",
        b"CONNECT xn--bcher-kva.example:443 HTTP/1.1",
        "CONNECT bücher.example:443 HTTP/1.1".encode(),
        b"CONNECT a.example:0 HTTP/1.1",
        b"CONNECT a.example:65536 HTTP/1.1",
        b"CONNECT a.example:+443 HTTP/1.1",
        b"CONNECT a.example HTTP/1.1",
        b"CONNECT a.example:443 HTTP/2",
        b"CONNECT  a.example:443 HTTP/1.1",
        b"connect a.example:443 HTTP/1.1",
        b"CONNECT a.example:443 HTTP/1.1 ",
        b"CONNECT a.example:443 HTTP/1.1\n",
    ],
)
def test_parse_connect_refuses(line):
    with pytest.raises(ValueError):
        parse_connect(line)


# --- policy --------------------------------------------------------------


def test_policy_from_env_requires_allow():
    for env in ({}, {"EGRESS_ALLOW": ""}, {"EGRESS_ALLOW": " , "}):
        with pytest.raises(ValueError):
            Policy.from_env(env)


def test_a_forward_only_relay_starts_with_no_allow_list_and_tunnels_nothing():
    """The base stack's egress service only forwards Whisper for the console: CONNECT stays default deny."""
    p = Policy.from_env({"EGRESS_FORWARD": "8711=host.containers.internal:8711"})
    assert p.connect == frozenset() and p.forwards == {8711: ("host.containers.internal", 8711)}


def test_policy_from_env_parses_allow_and_forward():
    p = Policy.from_env(
        {"EGRESS_ALLOW": f"{NAME}:443, Example.org:8443", "EGRESS_FORWARD": "8711=gateway.test:8711"}
    )
    assert p.connect == {(NAME, 443), ("example.org", 8443)}
    assert p.forwards == {8711: ("gateway.test", 8711)}


@pytest.mark.parametrize(
    "env",
    [
        {"EGRESS_ALLOW": "127.0.0.1:443"},
        {"EGRESS_ALLOW": "api.anthropic.com"},
        {"EGRESS_ALLOW": f"{NAME}:443", "EGRESS_FORWARD": "8711"},
        {"EGRESS_ALLOW": f"{NAME}:443", "EGRESS_FORWARD": "8711=host"},
        {"EGRESS_ALLOW": f"{NAME}:443", "EGRESS_FORWARD": "x=h:1"},
        {"EGRESS_ALLOW": f"{NAME}:443", "EGRESS_FORWARD": "1=h:1,1=h:2"},
    ],
)
def test_policy_from_env_rejects_bad_entries(env):
    with pytest.raises(ValueError):
        Policy.from_env(env)


# --- resolve_public ------------------------------------------------------


def _answers(addrs):
    return [
        (socket.AF_INET6 if ":" in a else socket.AF_INET, socket.SOCK_STREAM, 6, "", (a, 443) + ((0, 0) if ":" in a else ()))
        for a in addrs
    ]


def test_resolve_public_refuses_private_loopback_linklocal_and_mixed(monkeypatch):
    async def go():
        loop = asyncio.get_running_loop()
        for answers in (
            ["10.0.0.1"],
            ["172.16.0.1"],
            ["192.168.1.1"],
            ["127.0.0.1"],
            ["169.254.169.254"],
            ["0.0.0.0"],
            ["::1"],
            ["fe80::1"],
            ["fc00::1"],
            ["::ffff:127.0.0.1"],
            ["100.64.0.1"],
            ["93.184.216.34", "10.0.0.1"],
            [],
        ):
            async def fake(*a, _r=answers, **k):
                return _answers(_r)

            monkeypatch.setattr(loop, "getaddrinfo", fake)
            with pytest.raises(PermissionError):
                await resolve_public(NAME, 443)

    run(go())


def test_resolve_public_returns_first_public_address(monkeypatch):
    async def go():
        async def fake(*a, **k):
            return _answers(["93.184.216.34", "93.184.216.35"])

        monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", fake)
        assert await resolve_public(NAME, 443) == "93.184.216.34"

    run(go())


def test_name_resolving_to_private_is_denied_with_no_connection(monkeypatch):
    async def go():
        async def fake(*a, **k):
            return _answers(["127.0.0.1"])

        monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", fake)
        async with Echo().up() as echo, running(Policy(frozenset({(NAME, echo.port)}), {})) as (p,):
            resp = await exchange(p, connect_req(f"{NAME}:{echo.port}".encode()))
            assert status(resp) == 403
            assert echo.conns == 0

    run(go())


# --- handle --------------------------------------------------------------


def test_allowed_connect_tunnels_both_ways_and_connects_once():
    async def go():
        async with Echo().up() as echo:
            res = Resolver()
            policy = Policy(frozenset({(NAME, echo.port)}), {})
            async with running(policy, resolver=res) as (p,):
                r, w = await asyncio.open_connection("127.0.0.1", p)
                w.write(connect_req(f"API.Anthropic.com:{echo.port}".encode()))
                head = await asyncio.wait_for(r.readuntil(b"\r\n\r\n"), 5)
                assert status(head) == 200
                w.write(b"ping")
                assert await asyncio.wait_for(r.readexactly(4), 5) == b"ping"
                w.write(b"pong!")
                assert await asyncio.wait_for(r.readexactly(5), 5) == b"pong!"
                w.close()
                assert res.calls == [(NAME, echo.port)]
                assert echo.conns == 1

    run(go())


def test_unlisted_host_denied_without_resolving_or_connecting():
    async def go():
        async with Echo().up() as echo:
            res = Resolver()
            policy = Policy(frozenset({(NAME, echo.port)}), {})
            async with running(policy, resolver=res) as (p,):
                resp = await exchange(p, connect_req(f"other.example:{echo.port}".encode()))
                assert status(resp) == 403
                assert res.calls == [] and echo.conns == 0

    run(go())


@pytest.mark.parametrize(
    "target",
    [
        "127.0.0.1:8711",
        "[::1]:443",
        "0x7f.1:443",
        "10.0.0.5:443",
        "169.254.169.254:80",
        "2130706433:443",
        "localhost:443",
        "api.anthropic.com.:443",
        "api.anthropic.com@evil.example:443",
        "evil@api.anthropic.com:443",
        "api.anthropic.com:80",
        "api.anthropic.com:0",
        "api.anthropic.com:443@evil.example:443",
        "evil-api.anthropic.com:443",
        "xapi.anthropic.com:443",
        "api.anthropic.com.evil.example:443",
        "evil.example/api.anthropic.com:443",
        "api.anthropic.com․:443",
        "xn--pnthropic-t0a.com:443",
        "bücher.example:443",
    ],
)
def test_tunnel_attempts_refused(target):
    async def go():
        async with Echo().up() as echo:
            res = Resolver()
            policy = Policy(frozenset({(NAME, 443)}), {})
            async with running(policy, resolver=res) as (p,):
                resp = await exchange(p, connect_req(target.encode()))
                assert status(resp) in (400, 403)
                assert res.calls == [] and echo.conns == 0

    run(go())


def test_host_is_case_insensitive_only():
    async def go():
        async with Echo().up() as echo:
            policy = Policy(frozenset({(NAME, echo.port)}), {})
            async with running(policy, resolver=Resolver()) as (p,):
                ok = await asyncio.open_connection("127.0.0.1", p)
                ok[1].write(connect_req(f"API.ANTHROPIC.COM:{echo.port}".encode()))
                assert status(await asyncio.wait_for(ok[0].readuntil(b"\r\n\r\n"), 5)) == 200
                ok[1].close()
                dot = await exchange(p, connect_req(f"api.anthropic.com.:{echo.port}".encode()))
                assert status(dot) == 400

    run(go())


@pytest.mark.parametrize(
    "line", [b"GET http://example.com/ HTTP/1.1", b"POST / HTTP/1.1", b"CONNECT a:443 HTTP/2", b"\x00\x01", b"GET /healthz?x HTTP/1.1"]
)
def test_other_requests_refused(line):
    async def go():
        res = Resolver()
        async with running(Policy(frozenset({(NAME, 443)}), {}), resolver=res) as (p,):
            resp = await exchange(p, line + b"\r\n\r\n")
            assert status(resp) in (400, 405)
            assert res.calls == []

    run(go())


def test_oversize_header_closed_with_400():
    async def go():
        async with running(Policy(frozenset({(NAME, 443)}), {})) as (p,):
            resp = await exchange(p, connect_req(f"{NAME}:443".encode(), b"X: " + b"a" * 5000 + b"\r\n"))
            assert status(resp) == 400
            resp = await exchange(p, b"CONNECT " + b"a" * 5000)  # no terminator, endless line
            assert status(resp) == 400

    run(go())


def test_slow_header_closed(monkeypatch):
    monkeypatch.setattr(proxy, "HEADER_TIMEOUT", 0.2)

    async def go():
        async with running(Policy(frozenset({(NAME, 443)}), {})) as (p,):
            resp = await exchange(p, b"CONNECT api.anth", wait=3)  # never finishes the header
            assert status(resp) in (0, 400, 408)

    run(go())


def test_idle_tunnel_is_closed(monkeypatch):
    monkeypatch.setattr(proxy, "IDLE_TIMEOUT", 0.3)

    async def go():
        async with Echo().up() as echo:
            policy = Policy(frozenset({(NAME, echo.port)}), {})
            async with running(policy, resolver=Resolver()) as (p,):
                r, w = await asyncio.open_connection("127.0.0.1", p)
                w.write(connect_req(f"{NAME}:{echo.port}".encode()))
                await asyncio.wait_for(r.readuntil(b"\r\n\r\n"), 5)
                assert await asyncio.wait_for(r.read(-1), 3) == b""
                w.close()

    run(go())


def test_total_time_limit_closes_a_busy_tunnel(monkeypatch):
    monkeypatch.setattr(proxy, "TOTAL_TIMEOUT", 0.6)

    async def go():
        async with Echo().up() as echo:
            policy = Policy(frozenset({(NAME, echo.port)}), {})
            async with running(policy, resolver=Resolver()) as (p,):
                r, w = await asyncio.open_connection("127.0.0.1", p)
                w.write(connect_req(f"{NAME}:{echo.port}".encode()))
                await asyncio.wait_for(r.readuntil(b"\r\n\r\n"), 5)

                async def chatter():
                    while True:
                        w.write(b"x")
                        await asyncio.sleep(0.1)

                task = asyncio.create_task(chatter())
                try:
                    await asyncio.wait_for(r.read(-1), 3)  # returns only when the proxy closes
                finally:
                    task.cancel()
                w.close()

    run(go())


def test_upstream_unreachable_answers_502():
    async def go():
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        dead = s.getsockname()[1]
        s.close()
        policy = Policy(frozenset({(NAME, dead)}), {})
        async with running(policy, resolver=Resolver()) as (p,):
            assert status(await exchange(p, connect_req(f"{NAME}:{dead}".encode()))) == 502

    run(go())


def test_healthz_ok():
    async def go():
        async with running(Policy(frozenset({(NAME, 443)}), {})) as (p,):
            resp = await exchange(p, b"GET /healthz HTTP/1.1\r\nHost: x\r\n\r\n")
            assert status(resp) == 200 and resp.endswith(b"ok")

    run(go())


def test_handle_is_usable_directly_with_a_resolver():
    async def go():
        async with Echo().up() as echo:
            policy = Policy(frozenset({(NAME, echo.port)}), {})
            server = await asyncio.start_server(
                lambda r, w: handle(r, w, policy, Resolver()), "127.0.0.1", 0
            )
            port = server.sockets[0].getsockname()[1]
            r, w = await asyncio.open_connection("127.0.0.1", port)
            w.write(connect_req(f"{NAME}:{echo.port}".encode()))
            assert status(await r.readuntil(b"\r\n\r\n")) == 200
            w.close()
            server.close()

    run(go())


# --- forwards, cap, log --------------------------------------------------


def test_forward_pipes_only_its_port():
    async def go():
        async with Echo().up() as echo:
            policy = Policy(frozenset({(NAME, 443)}), {0: ("127.0.0.1", echo.port)})
            async with running(policy) as (proxy_port, fwd_port):
                r, w = await asyncio.open_connection("127.0.0.1", fwd_port)
                w.write(b"hello")
                assert await asyncio.wait_for(r.readexactly(5), 5) == b"hello"
                w.close()
                s = socket.socket()
                s.bind(("127.0.0.1", 0))
                free = s.getsockname()[1]
                s.close()
                with pytest.raises(OSError):
                    await asyncio.open_connection("127.0.0.1", free)

    run(go())


def test_forward_target_down_closes_quickly():
    async def go():
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        dead = s.getsockname()[1]
        s.close()
        policy = Policy(frozenset({(NAME, 443)}), {0: ("127.0.0.1", dead)})
        async with running(policy) as (_, fwd_port):
            r, w = await asyncio.open_connection("127.0.0.1", fwd_port)
            assert await asyncio.wait_for(r.read(-1), 3) == b""
            w.close()

    run(go())


def test_connection_cap_answers_503():
    async def go():
        async with running(Policy(frozenset({(NAME, 443)}), {}), max_connections=2) as (p,):
            held = [await asyncio.open_connection("127.0.0.1", p) for _ in range(2)]
            await asyncio.sleep(0.2)
            assert status(await exchange(p, b"GET /healthz HTTP/1.1\r\n\r\n")) == 503
            for _, w in held:
                w.close()

    run(go())


# --- the route-filtered HTTP forward (model-relay: Ollama for the local profile) ------------------------------------

ROUTES = {"EGRESS_HTTP_FORWARD": "0=127.0.0.1:1", "EGRESS_HTTP_ROUTES": "POST /v1/chat/completions,GET /v1/models"}


class Http:
    """A loopback upstream that records each connection's bytes and answers one fixed response, then closes."""

    def __init__(self):
        self.got: list[bytes] = []
        self.port = 0

    async def _serve(self, reader, writer):
        data = b""
        try:
            while b"\r\n\r\n" not in data:
                if not (chunk := await reader.read(65536)):
                    break
                data += chunk
            try:
                data += await asyncio.wait_for(reader.read(65536), 0.2)
            except TimeoutError:
                pass
        except OSError:
            pass
        self.got.append(data)
        writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\nok")
        await writer.drain()
        writer.close()

    @asynccontextmanager
    async def up(self):
        server = await asyncio.start_server(self._serve, "127.0.0.1", 0)
        self.port = server.sockets[0].getsockname()[1]
        try:
            yield self
        finally:
            server.close()


def http_policy(port):
    return Policy(frozenset(), {}, {0: ("127.0.0.1", port)},
                  frozenset({("POST", "/v1/chat/completions"), ("GET", "/v1/models")}))


def test_http_forward_policy_from_env():
    p = Policy.from_env(ROUTES)
    assert p.connect == frozenset() and p.forwards == {} and p.http_forwards == {0: ("127.0.0.1", 1)}
    assert p.routes == {("POST", "/v1/chat/completions"), ("GET", "/v1/models")}
    for env in ({"EGRESS_HTTP_FORWARD": "11434=h:11434"},  # no route: it would pass nothing
                {**ROUTES, "EGRESS_HTTP_ROUTES": "post /v1/models"}, {**ROUTES, "EGRESS_HTTP_ROUTES": "GET v1/models"},
                {**ROUTES, "EGRESS_HTTP_ROUTES": "GET /v1/models?x=1"},
                {**ROUTES, "EGRESS_FORWARD": "0=h:1"}):  # one port, two forwards
        with pytest.raises(ValueError):
            Policy.from_env(env)


def test_http_forward_passes_a_listed_route_with_host_set_and_one_request_per_connection():
    async def go():
        async with Http().up() as up:
            async with running(http_policy(up.port)) as (_, fwd):
                resp = await exchange(fwd, b"POST /v1/chat/completions HTTP/1.1\r\nHost: model-relay:11434\r\n"
                                           b"Connection: keep-alive\r\nUpgrade: h2c\r\nContent-Length: 2\r\n\r\n{}")
            assert status(resp) == 200 and resp.endswith(b"ok")
            [got] = up.got
            head, _, body = got.partition(b"\r\n\r\n")
            lines = head.split(b"\r\n")
            assert lines[0] == b"POST /v1/chat/completions HTTP/1.1" and body == b"{}"
            assert f"Host: 127.0.0.1:{up.port}".encode() in lines and b"Connection: close" in lines  # Ollama refuses a foreign Host
            assert not any(x.lower().startswith((b"upgrade", b"connection: keep-alive", b"host: model-relay")) for x in lines)

    run(go())


@pytest.mark.parametrize("line", [b"POST /api/pull HTTP/1.1", b"DELETE /api/delete HTTP/1.1", b"POST /api/create HTTP/1.1",
                                  b"GET /v1/models?all=1 HTTP/1.1", b"GET /v1/models/../../api/tags HTTP/1.1",
                                  b"GET http://127.0.0.1:11434/v1/models HTTP/1.1", b"POST /v1/chat/completions HTTP/2"])
def test_http_forward_refuses_any_other_route_without_connecting(line):
    async def go():
        async with Http().up() as up:
            async with running(http_policy(up.port)) as (_, fwd):
                resp = await exchange(fwd, line + b"\r\nHost: x\r\n\r\n")
            assert status(resp) in (400, 403) and up.got == []

    run(go())


def test_http_forward_refuses_a_body_framed_two_ways_and_a_bad_header():
    async def go():
        async with Http().up() as up:
            async with running(http_policy(up.port)) as (_, fwd):
                both = await exchange(fwd, b"POST /v1/chat/completions HTTP/1.1\r\nContent-Length: 2\r\n"
                                           b"Transfer-Encoding: chunked\r\n\r\n")
                bad = await exchange(fwd, b"GET /v1/models HTTP/1.1\r\nno colon here\r\n\r\n")
            assert status(both) == 400 and status(bad) == 400 and up.got == []

    run(go())


def test_log_has_decision_and_counts_but_nothing_from_the_request(caplog):
    caplog.set_level(logging.INFO, logger="synapse.egress")

    async def go():
        async with Echo().up() as echo:
            policy = Policy(frozenset({(NAME, echo.port)}), {})
            async with running(policy, resolver=Resolver()) as (p,):
                r, w = await asyncio.open_connection("127.0.0.1", p)
                w.write(connect_req(f"{NAME}:{echo.port}".encode(), b"Proxy-Authorization: sekret\r\n"))
                await asyncio.wait_for(r.readuntil(b"\r\n\r\n"), 5)
                w.write(b"body-sekret")
                await asyncio.wait_for(r.readexactly(11), 5)
                w.close()
                await exchange(p, b"GET http://x.example/path-sekret?q=sekret HTTP/1.1\r\nCookie: sekret\r\n\r\n")
                await exchange(p, connect_req(b"evil.example:443", b"Authorization: sekret\r\n"))
                await exchange(p, connect_req("bücher-sekret.example:443".encode(), b"X: sekret\r\n"))
                await asyncio.sleep(0.2)

    run(go())
    assert "sekret" not in caplog.text and "path" not in caplog.text
    events = [json.loads(r.getMessage()) for r in caplog.records if r.name == "synapse.egress"]
    assert all(e["event"] == "egress" for e in events)
    assert {"allow", "deny"} <= {e["decision"] for e in events}
    done = [e for e in events if "bytes_up" in e]
    assert done and done[0]["bytes_up"] >= 11 and done[0]["bytes_down"] >= 11
