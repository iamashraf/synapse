import asyncio
import base64
import hashlib
import os
import socket
import ssl
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from synapse.pki.spec import IDENTITIES
from synapse.pki.store import write_identity
from synapse.tls import proxy
from synapse.tls.proxy import ProxyListener, parse_listeners, run_proxy
from tests.tlsutil import NOW, make_pki, raw_ctx

ROOT = Path(__file__).resolve().parent.parent
GUID = b"258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
ALLOW = frozenset({"agent", "callstate", "memory", "knowledge"})


class Upstream:
    """A plain TCP echo server that also answers a websocket upgrade. `connections` counts every accepted connection."""

    def __init__(self) -> None:
        self.connections = 0
        self.ready = threading.Event()

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.connections += 1
        first = True
        try:
            while data := await reader.read(65536):
                if first and data.startswith(b"GET") and b"Upgrade: websocket" in data:
                    key = next(l.split(b": ")[1] for l in data.split(b"\r\n") if l.startswith(b"Sec-WebSocket-Key"))
                    accept = base64.b64encode(hashlib.sha1(key + GUID).digest())
                    writer.write(b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                                 b"Sec-WebSocket-Accept: " + accept + b"\r\n\r\n")
                else:
                    writer.write(data)
                first = False
                await writer.drain()
        except OSError:
            pass
        finally:
            writer.close()

    def __enter__(self) -> "Upstream":
        def run() -> None:
            async def main() -> None:
                self.loop, self.stop = asyncio.get_running_loop(), asyncio.Event()
                server = await asyncio.start_server(self._handle, "127.0.0.1", 0)
                self.port = server.sockets[0].getsockname()[1]
                self.ready.set()
                await self.stop.wait()
                server.close()
            asyncio.run(main())
        self.thread = threading.Thread(target=run, daemon=True)
        self.thread.start()
        assert self.ready.wait(5)
        return self

    def __exit__(self, *exc) -> None:
        self.loop.call_soon_threadsafe(self.stop.set)
        self.thread.join(5)


class ProxyThread:
    def __init__(self, listeners: list[ProxyListener], upstream_port: int) -> None:
        self.listeners, self.upstream_port, self.ports = listeners, upstream_port, []
        self.ready, self.error = threading.Event(), None

    def __enter__(self) -> "ProxyThread":
        def run() -> None:
            async def main() -> None:
                self.loop, self.stop = asyncio.get_running_loop(), asyncio.Event()
                await run_proxy(self.listeners, ("127.0.0.1", self.upstream_port), stop=self.stop,
                                on_ready=lambda ports: (self.ports.extend(ports), self.ready.set()))
            try:
                asyncio.run(main())
            except BaseException as e:
                self.error = e
                self.ready.set()
        self.thread = threading.Thread(target=run, daemon=True)
        self.thread.start()
        assert self.ready.wait(10) and self.error is None, self.error
        return self

    def __exit__(self, *exc) -> None:
        self.loop.call_soon_threadsafe(self.stop.set)
        self.thread.join(10)


def exchange(port: int, ctx: ssl.SSLContext, payload: bytes = b"ping", sni: str = "livekit", timeout: float = 5) -> bytes:
    """Send payload through a TLS connection and return what comes back, or b"" if the proxy refused or closed."""
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=timeout) as raw, ctx.wrap_socket(raw, server_hostname=sni) as s:
            s.sendall(payload)
            return s.recv(65536)
    except (ssl.SSLError, ConnectionError, TimeoutError):
        return b""


def serial(port: int, ctx: ssl.SSLContext, sni: str = "livekit") -> str:
    ctx.check_hostname = False
    with socket.create_connection(("127.0.0.1", port), timeout=5) as raw, ctx.wrap_socket(raw, server_hostname=sni) as s:
        return s.getpeercert()["serialNumber"]


@pytest.fixture
def pki(tmp_path):
    ca = make_pki(tmp_path, NOW)
    return ca, tmp_path / "live"


def test_proxy_passes_bytes_and_websocket_upgrade(pki):
    _, live = pki
    with Upstream() as up, ProxyThread([ProxyListener("127.0.0.1", 0, live / "livekit-server", False)], up.port) as px:
        assert exchange(px.ports[0], raw_ctx(live, None), b"hello bytes") == b"hello bytes"
        key = base64.b64encode(b"0123456789abcdef")
        request = (b"GET /rtc HTTP/1.1\r\nHost: livekit\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                   b"Sec-WebSocket-Key: " + key + b"\r\nSec-WebSocket-Version: 13\r\n\r\n")
        ctx = raw_ctx(live, None)
        with socket.create_connection(("127.0.0.1", px.ports[0]), timeout=5) as raw, ctx.wrap_socket(raw, server_hostname="livekit") as s:
            s.sendall(request)
            reply = s.recv(4096)
            assert reply.startswith(b"HTTP/1.1 101") and base64.b64encode(hashlib.sha1(key + GUID).digest()) in reply
            s.sendall(b"\x81\x04frame")
            assert s.recv(4096) == b"\x81\x04frame"


def test_proxy_mtls_listener_refuses_no_cert_other_ca_expired_and_not_allowed(pki):
    _, live = pki
    with Upstream() as up, ProxyThread([ProxyListener("127.0.0.1", 0, live / "langfuse-server", True, ALLOW)], up.port) as px:
        port = px.ports[0]
        assert exchange(port, raw_ctx(live, "agent-client"), sni="langfuse-web") == b"ping"
        assert up.connections == 1
        for refused in (None, "agent-otherca-client", "agent-expired-client", "tts-client"):
            assert exchange(port, raw_ctx(live, refused), sni="langfuse-web") == b"", refused
        time.sleep(0.2)
        assert up.connections == 1


def test_proxy_server_only_listener_accepts_no_client_cert(pki):
    _, live = pki
    with Upstream() as up, ProxyThread([ProxyListener("127.0.0.1", 0, live / "langfuse-server", False)], up.port) as px:
        assert exchange(px.ports[0], raw_ctx(live, None), sni="langfuse-web") == b"ping"


def test_proxy_serves_two_listeners_with_their_own_rules(pki):
    _, live = pki
    listeners = [ProxyListener("127.0.0.1", 0, live / "langfuse-server", False),
                 ProxyListener("127.0.0.1", 0, live / "langfuse-server", True, frozenset({"agent"}))]
    with Upstream() as up, ProxyThread(listeners, up.port) as px:
        open_port, mtls_port = px.ports
        assert exchange(open_port, raw_ctx(live, None), sni="langfuse-web") == b"ping"
        assert exchange(mtls_port, raw_ctx(live, None), sni="langfuse-web") == b""
        assert exchange(mtls_port, raw_ctx(live, "callstate-client"), sni="langfuse-web") == b""
        assert exchange(mtls_port, raw_ctx(live, "agent-client"), sni="langfuse-web") == b"ping"


def test_proxy_closes_client_when_upstream_down(pki, clock_bound):
    _, live = pki
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        dead = s.getsockname()[1]
    with ProxyThread([ProxyListener("127.0.0.1", 0, live / "livekit-server", False)], dead) as px:
        start = time.monotonic()
        assert exchange(px.ports[0], raw_ctx(live, None), timeout=6) == b""
        assert not clock_bound or time.monotonic() - start < 6


def test_proxy_exits_after_upstream_gone(pki, monkeypatch):
    _, live = pki
    up = Upstream().__enter__()
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        listen = s.getsockname()[1]
    env = {**os.environ, "PROXY_UPSTREAM_GRACE": "1.2"}
    p = subprocess.Popen([sys.executable, "-m", "synapse.tls.proxy", "--upstream", f"127.0.0.1:{up.port}",
                          "--listen", f"127.0.0.1:{listen}:{live / 'livekit-server'}"], cwd=ROOT, env=env,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        deadline = time.monotonic() + 10
        while exchange(listen, raw_ctx(live, None), timeout=1) != b"ping":
            assert time.monotonic() < deadline and p.poll() is None, "proxy did not come up"
            time.sleep(0.1)
        up.__exit__()
        assert p.wait(timeout=10) == 3
    finally:
        if p.poll() is None:
            p.kill()
            p.wait()


def test_proxy_stays_up_while_upstream_answers(pki, monkeypatch):
    _, live = pki
    monkeypatch.setenv("PROXY_UPSTREAM_GRACE", "0.6")
    with Upstream() as up, ProxyThread([ProxyListener("127.0.0.1", 0, live / "livekit-server", False)], up.port) as px:
        time.sleep(1.5)
        assert exchange(px.ports[0], raw_ctx(live, None)) == b"ping"
        assert px.error is None


def test_proxy_reload_new_cert_keeps_open_websocket(pki, monkeypatch):
    ca, live = pki
    monkeypatch.setenv("TLS_RELOAD_SECONDS", "0.2")
    with Upstream() as up, ProxyThread([ProxyListener("127.0.0.1", 0, live / "livekit-server", False)], up.port) as px:
        ctx = raw_ctx(live, None)
        with socket.create_connection(("127.0.0.1", px.ports[0]), timeout=5) as raw, ctx.wrap_socket(raw, server_hostname="livekit") as live_conn:
            live_conn.sendall(b"before")
            assert live_conn.recv(64) == b"before"
            old = serial(px.ports[0], raw_ctx(live, None))
            write_identity(live, "livekit-server", ca.issue(IDENTITIES["livekit"], "server", NOW))
            deadline = time.monotonic() + 5
            while serial(px.ports[0], raw_ctx(live, None)) == old:
                assert time.monotonic() < deadline, "the new certificate was never served"
                time.sleep(0.1)
            live_conn.sendall(b"after")
            assert live_conn.recv(64) == b"after"


def test_plain_http_to_proxy_fails(pki):
    _, live = pki
    with Upstream() as up, ProxyThread([ProxyListener("127.0.0.1", 0, live / "livekit-server", False)], up.port) as px:
        with socket.create_connection(("127.0.0.1", px.ports[0]), timeout=5) as s:
            s.sendall(b"GET / HTTP/1.1\r\nHost: livekit\r\n\r\n")
            try:
                reply = s.recv(4096)
            except (ConnectionError, TimeoutError):
                reply = b""
        assert not reply.startswith(b"HTTP/")
        time.sleep(0.2)
        assert up.connections == 0


def test_proxy_caps_connections_per_listener(pki, monkeypatch):
    _, live = pki
    monkeypatch.setattr(proxy, "MAX_CONNECTIONS", 2)
    with Upstream() as up, ProxyThread([ProxyListener("127.0.0.1", 0, live / "livekit-server", False)], up.port) as px:
        ctx = raw_ctx(live, None)
        held = []
        try:
            for _ in range(2):
                raw = socket.create_connection(("127.0.0.1", px.ports[0]), timeout=5)
                s = ctx.wrap_socket(raw, server_hostname="livekit")
                s.sendall(b"hold")
                assert s.recv(16) == b"hold"
                held.append(s)
            assert exchange(px.ports[0], raw_ctx(live, None)) == b""
        finally:
            [s.close() for s in held]
        time.sleep(0.3)
        assert exchange(px.ports[0], raw_ctx(live, None)) == b"ping"


def _held(port, ctx, n):
    held = []
    for _ in range(n):
        raw = socket.create_connection(("127.0.0.1", port), timeout=5)
        s = ctx.wrap_socket(raw, server_hostname="livekit")
        s.sendall(b"hold")
        assert s.recv(16) == b"hold"
        held.append(s)
    return held


def test_one_address_cannot_use_every_slot_and_the_cap_is_logged_once_a_minute(pki, monkeypatch, caplog):
    _, live = pki
    monkeypatch.setattr(proxy, "MAX_PER_PEER", 2)
    caplog.set_level("WARNING", logger="synapse.tls.proxy")
    with Upstream() as up, ProxyThread([ProxyListener("127.0.0.1", 0, live / "livekit-server", False)], up.port) as px:
        held = _held(px.ports[0], raw_ctx(live, None), 2)
        try:
            assert [exchange(px.ports[0], raw_ctx(live, None)) for _ in range(3)] == [b"", b"", b""]
        finally:
            [s.close() for s in held]
        time.sleep(0.3)
        assert exchange(px.ports[0], raw_ctx(live, None)) == b"ping"  # the slots came back
    capped = [r for r in caplog.records if "connections from one address" in r.getMessage()]
    assert len(capped) == 1


def test_an_idle_connection_on_the_browser_listener_is_closed_but_a_busy_one_is_not(pki, monkeypatch):
    _, live = pki
    monkeypatch.setattr(proxy, "IDLE_TIMEOUT", 0.6)
    with Upstream() as up, ProxyThread([ProxyListener("127.0.0.1", 0, live / "livekit-server", False)], up.port) as px:
        raw = socket.create_connection(("127.0.0.1", px.ports[0]), timeout=5)
        with raw, raw_ctx(live, None).wrap_socket(raw, server_hostname="livekit") as s:
            for _ in range(4):  # 1.2 s of traffic every 0.3 s: longer than the idle limit, never idle
                s.sendall(b"x")
                assert s.recv(16) == b"x"
                time.sleep(0.3)
            s.settimeout(4)
            assert s.recv(16) == b""  # then silence: the proxy closes it


def test_parse_listeners():
    got = parse_listeners(["0.0.0.0:9980:/run/synapse/tls/server"], ["0.0.0.0:3443:/run/synapse/tls/server:agent,callstate"])
    assert got == [ProxyListener("0.0.0.0", 9980, Path("/run/synapse/tls/server"), False),
                   ProxyListener("0.0.0.0", 3443, Path("/run/synapse/tls/server"), True, frozenset({"agent", "callstate"}))]


def test_a_reader_that_holds_a_timeout_error_ends_the_pipe_instead_of_spinning():
    """An SSL shutdown timeout is stored on the reader as a TimeoutError; read() re-raises it on every call, so it must not count as idleness."""
    async def run() -> bool:
        reader = asyncio.StreamReader()
        reader.set_exception(TimeoutError("SSL shutdown timed out"))
        closed = []
        dst = type("W", (), {"close": lambda self: closed.append(1)})()
        await asyncio.wait_for(proxy._pipe(reader, dst, proxy._Activity(300.0)), 2)
        return bool(closed)

    assert asyncio.run(run())
