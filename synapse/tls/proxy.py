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

from synapse.tls.asgi import Listener, ServerTls, reload_interval
from synapse.tls.identity import peer_identity

log = logging.getLogger("synapse.tls.proxy")
HANDSHAKE_TIMEOUT = 10.0
CONNECT_TIMEOUT = 5.0
MAX_CONNECTIONS = 256
UPSTREAM_GRACE = 30.0
EXIT_UPSTREAM_GONE = 3


@dataclass
class ProxyListener:
    host: str
    port: int
    folder: Path
    require_client_cert: bool
    allow: frozenset[str] = field(default_factory=frozenset)


async def _pipe(src: asyncio.StreamReader, dst: asyncio.StreamWriter) -> None:
    try:
        while data := await src.read(65536):
            dst.write(data)
            await dst.drain()
        if dst.can_write_eof():
            dst.write_eof()  # a plain upstream sees the client finish; a TLS peer cannot half-close, so it is closed below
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

    async def handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        if self.active >= MAX_CONNECTIONS:
            return await _close(writer)
        self.active += 1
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
            await asyncio.gather(_pipe(reader, up_writer), _pipe(up_reader, writer))
        finally:
            self.active -= 1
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
            if isinstance(r, Exception):  # a cancel is not one: only a task that failed on its own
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
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s %(message)s")
    asyncio.run(run_proxy(parse_listeners(a.listen, a.listen_mtls), _host_port(a.upstream)))


if __name__ == "__main__":
    main(sys.argv[1:])
