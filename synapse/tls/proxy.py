"""A TLS terminating proxy for products with no TLS setting (LiveKit's main listener, the Langfuse page).

It runs in the product's network namespace, so the product binds to loopback and this proxy owns the published port. It never answers
for the product: if the upstream cannot be reached, the client is closed.

    python -m synapse.tls.proxy --upstream 127.0.0.1:7880 --listen 0.0.0.0:9980:/run/synapse/tls/server
        [--listen-mtls 0.0.0.0:3443:/run/synapse/tls/server:agent,callstate,memory,knowledge]
"""
import argparse
import asyncio
import contextlib
import logging
import os
import signal
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from synapse.logsetup import configure_logging
from synapse.tls.asgi import Listener, ServerTls, reload_interval
from synapse.tls.identity import peer_identity

log = logging.getLogger("synapse.tls.proxy")
HANDSHAKE_TIMEOUT = 10.0
CONNECT_TIMEOUT = 5.0
MAX_CONNECTIONS = 256
MAX_PER_PEER = 32  # per client address, on a listener with no client certificate: one client cannot use up every slot
IDLE_TIMEOUT = 300.0  # seconds with no byte either way on such a listener (LiveKit pings its websockets far more often)
CAP_LOG_EVERY = 60.0
UPSTREAM_GRACE = 30.0
EXIT_UPSTREAM_GONE = 3


@dataclass
class ProxyListener:
    host: str
    port: int
    folder: Path
    require_client_cert: bool
    allow: frozenset[str] = field(default_factory=frozenset)


class _Activity:
    """When a connection last moved a byte in either direction, shared by its two pipes."""

    def __init__(self, idle: float) -> None:
        self.idle, self.last = idle, time.monotonic()


async def _pipe(src: asyncio.StreamReader, dst: asyncio.StreamWriter, act: _Activity | None = None) -> None:
    try:
        while True:
            if act is None:
                data = await src.read(65536)
            else:
                try:
                    data = await asyncio.wait_for(src.read(65536), act.idle)
                except asyncio.TimeoutError:
                    # A TimeoutError the reader itself holds (a TLS shutdown timeout) is not our idle timeout: read() re-raises it at once,
                    # so looping on it spins forever and every pass chains one more exception, until the container is OOMKilled.
                    if src.exception() is None and time.monotonic() - act.last < act.idle:
                        continue  # the other direction moved: this one is only quiet
                    return dst.close()
                act.last = time.monotonic()
            if not data:
                break
            dst.write(data)
            await dst.drain()
        if dst.can_write_eof():
            dst.write_eof()
        else:
            dst.close()
    except OSError:
        dst.close()


async def _close(writer: asyncio.StreamWriter) -> None:
    writer.close()
    with contextlib.suppress(OSError, asyncio.TimeoutError):
        await asyncio.wait_for(writer.wait_closed(), 2)


class _Connections:
    def __init__(self, listener: ProxyListener, upstream: tuple[str, int]) -> None:
        self.listener, self.upstream, self.active = listener, upstream, 0
        self.per_peer: dict[str, int] = {}
        self._last_cap_log = -CAP_LOG_EVERY
        self._capped_since_log = 0

    def _log_cap(self, why: str) -> None:
        """One line a minute, with how many connections it refused since the last one."""
        self._capped_since_log += 1
        now = time.monotonic()
        if now - self._last_cap_log >= CAP_LOG_EVERY:
            log.warning("port %d: %s; refused %d connection(s) since the last report", self.listener.port, why, self._capped_since_log)
            self._last_cap_log, self._capped_since_log = now, 0

    async def handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        peername = writer.get_extra_info("peername")
        addr = str(peername[0]) if peername else ""
        browser = not self.listener.require_client_cert  # no client certificate: anyone who can reach the port
        if self.active >= MAX_CONNECTIONS:
            self._log_cap(f"at the cap of {MAX_CONNECTIONS} connections")
            return await _close(writer)
        if browser and self.per_peer.get(addr, 0) >= MAX_PER_PEER:
            self._log_cap(f"{MAX_PER_PEER} connections from one address")
            return await _close(writer)
        self.active += 1
        self.per_peer[addr] = self.per_peer.get(addr, 0) + 1
        up_writer = None
        try:
            if self.listener.require_client_cert:
                ssl_object = writer.get_extra_info("ssl_object")
                peer = peer_identity(ssl_object.getpeercert() if ssl_object else None)
                if peer not in self.listener.allow:
                    log.warning("refused %s on port %d", peer, self.listener.port)
                    return await _close(writer)
            try:
                up_reader, up_writer = await asyncio.wait_for(asyncio.open_connection(*self.upstream), CONNECT_TIMEOUT)
            except (OSError, asyncio.TimeoutError):
                return await _close(writer)  # never answer for the product
            act = _Activity(IDLE_TIMEOUT) if browser else None
            await asyncio.gather(_pipe(reader, up_writer, act), _pipe(up_reader, writer, act))
        finally:
            self.active -= 1
            if self.per_peer[addr] <= 1:
                del self.per_peer[addr]
            else:
                self.per_peer[addr] -= 1
            await _close(writer)
            if up_writer is not None:
                await _close(up_writer)


async def _watch_upstream(upstream: tuple[str, int], grace: float) -> None:
    """Return once the upstream has refused connections for `grace` seconds."""
    last_ok = time.monotonic()
    while True:
        await asyncio.sleep(grace / 6)
        try:
            _, w = await asyncio.wait_for(asyncio.open_connection(*upstream), CONNECT_TIMEOUT)
            await _close(w)
            last_ok = time.monotonic()
        except (OSError, asyncio.TimeoutError):
            if time.monotonic() - last_ok >= grace:
                return


async def run_proxy(listeners: list[ProxyListener], upstream: tuple[str, int], *, stop: asyncio.Event | None = None,
                    on_ready: Callable[[list[int]], None] | None = None) -> None:
    """Serve until `stop` is set or SIGINT/SIGTERM arrives. Exits with code 3 if the upstream stays unreachable for 30 s
    (PROXY_UPSTREAM_GRACE overrides it), so that `restart: unless-stopped` restarts the proxy into the product's new namespace."""
    stop = stop or asyncio.Event()
    loop = asyncio.get_running_loop()
    if threading.current_thread() is threading.main_thread():
        for sig in (signal.SIGINT, signal.SIGTERM):
            loop.add_signal_handler(sig, stop.set)
    grace = float(os.environ.get("PROXY_UPSTREAM_GRACE", UPSTREAM_GRACE))
    tls = [ServerTls(Listener(f"proxy-{l.port}", l.host, l.port, l.folder, l.require_client_cert)) for l in listeners]
    servers = [await asyncio.start_server(_Connections(l, upstream).handle, l.host, l.port, ssl=t.context,
                                          ssl_handshake_timeout=HANDSHAKE_TIMEOUT) for l, t in zip(listeners, tls)]
    background = [asyncio.create_task(t.reload_forever(reload_interval())) for t in tls]
    gone = asyncio.create_task(_watch_upstream(upstream, grace))
    stopper = asyncio.create_task(stop.wait())
    try:
        if on_ready:
            on_ready([s.sockets[0].getsockname()[1] for s in servers])
        done, _ = await asyncio.wait([gone, stopper], return_when=asyncio.FIRST_COMPLETED)
    finally:
        for s in servers:
            s.close()
        for t in (*background, gone, stopper):
            t.cancel()
        for r in await asyncio.gather(*background, gone, stopper, return_exceptions=True):
            if isinstance(r, Exception):
                log.error("proxy task failed: %s", type(r).__name__)
    if gone in done:
        log.error("upstream %s:%d unreachable; exiting so the container restarts", *upstream)
        raise SystemExit(EXIT_UPSTREAM_GONE)


def _host_port(text: str) -> tuple[str, int]:
    host, _, port = text.rpartition(":")
    return host, int(port)


def parse_listeners(listen: list[str], listen_mtls: list[str]) -> list[ProxyListener]:
    out = []
    for text in listen:
        host, port, folder = text.split(":", 2)
        out.append(ProxyListener(host, int(port), Path(folder), False))
    for text in listen_mtls:
        host, port, rest = text.split(":", 2)
        folder, _, allow = rest.rpartition(":")
        out.append(ProxyListener(host, int(port), Path(folder), True, frozenset(a for a in allow.split(",") if a)))
    return out


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(prog="python -m synapse.tls.proxy")
    p.add_argument("--upstream", required=True, help="HOST:PORT of the product, plain TCP")
    p.add_argument("--listen", action="append", default=[], help="HOST:PORT:FOLDER, server-only TLS")
    p.add_argument("--listen-mtls", action="append", default=[], help="HOST:PORT:FOLDER:ID1,ID2, client certificate required")
    a = p.parse_args(argv)
    if not (a.listen or a.listen_mtls):
        p.error("at least one --listen or --listen-mtls is required")
    configure_logging()
    asyncio.run(run_proxy(parse_listeners(a.listen, a.listen_mtls), _host_port(a.upstream)))


if __name__ == "__main__":
    main(sys.argv[1:])
