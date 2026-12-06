"""Serve an ASGI app over mutual TLS: peer identity per connection, a deny-by-default route policy, certificates that reload."""
import asyncio
import contextlib
import json
import logging
import os
import signal
import ssl
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path

import uvicorn
from starlette.routing import Match, Mount
from uvicorn.protocols.http.h11_impl import H11Protocol

from synapse.serving import server_config
from synapse.tls.files import TlsFolder, server_context
from synapse.tls.identity import allowed, peer_identity

log = logging.getLogger("synapse.tls")
_DENIED = json.dumps({"detail": "identity not allowed"}).encode()


@dataclass
class Listener:
    name: str
    host: str
    port: int
    folder: Path
    require_client_cert: bool
    anonymous: str | None = None  # the principal of a connection with no client certificate (the browser listener)


def reload_interval() -> float:
    return float(os.environ.get("TLS_RELOAD_SECONDS", "30"))


class ServerTls:
    """One listener's TLS state. New handshakes use the newest valid certificate; open connections keep theirs."""

    def __init__(self, listener: Listener) -> None:
        self.listener = listener
        self.folder = TlsFolder(listener.folder)
        self._fingerprint = self.folder.fingerprint()
        self._refused: tuple | None = None
        self.context = server_context(listener.folder, require_client_cert=listener.require_client_cert)
        self._current = self.context
        # The listening socket keeps this one context. Each handshake switches to the newest validated one here. The callback
        # also runs when the client sends no server name. Mutating the live context instead would let a half-written pair
        # empty its certificate slot, so a context is only ever built whole and swapped as a whole.
        self.context.sni_callback = self._pick

    def _pick(self, sock: ssl.SSLObject, server_name: str | None, initial: ssl.SSLContext) -> None:
        sock.context = self._current

    def reload(self) -> bool:
        """Build a fresh context if the files changed. A refused pair keeps the old one, with one warning per change."""
        fingerprint = self.folder.fingerprint()
        if fingerprint == self._fingerprint or fingerprint == self._refused:
            return False
        try:
            fresh = server_context(self.listener.folder, require_client_cert=self.listener.require_client_cert)
        except ValueError as e:
            self._refused = fingerprint
            log.warning("tls reload refused for %s: %s", self.listener.name, e)
            return False
        self._current, self._fingerprint, self._refused = fresh, fingerprint, None
        with contextlib.suppress(ssl.SSLError, OSError):  # a CA added by a rollover must also be trusted for client certificates
            self.context.load_verify_locations(cafile=str(self.listener.folder / "ca.crt"))
        log.info("tls reloaded for %s", self.listener.name)
        return True

    async def reload_forever(self, interval: float) -> None:
        while True:
            await asyncio.sleep(interval)
            try:
                self.reload()
            except Exception as e:  # an unreadable folder this round: the old context serves, the next round tries again
                log.warning("tls reload failed for %s: %s", self.listener.name, type(e).__name__)


def mtls_protocol(listener: Listener) -> type[H11Protocol]:
    """An HTTP/1.1 protocol that records who the peer is, from its certificate, in the state every request sees."""

    class MtlsProtocol(H11Protocol):
        def connection_made(self, transport: asyncio.Transport) -> None:
            super().connection_made(transport)
            ssl_object = transport.get_extra_info("ssl_object")
            peer = peer_identity(ssl_object.getpeercert() if ssl_object else None) or listener.anonymous
            self.app_state = {**self.app_state, "peer": peer}
            if listener.require_client_cert and peer is None:
                transport.close()

    return MtlsProtocol


def _route_key(route, scope: dict) -> str:
    if isinstance(route, Mount):
        return f"MOUNT {route.path or '/'}"
    return f"{scope.get('method', 'WEBSOCKET')} {route.path}"


class PolicyMiddleware:
    """Pure ASGI. Looks up the route the request will reach and answers 403 before the body is read if the peer may not use it.

    A request that matches no route is left to the app's own 404 or 405: no handler runs and no body is read.
    """

    def __init__(self, app, policy: Mapping[str, frozenset[str]], routes=None) -> None:
        self.app, self.policy = app, policy
        self.routes = routes if routes is not None else app.routes

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] not in ("http", "websocket"):
            return await self.app(scope, receive, send)
        for route in self.routes:
            match, _ = route.matches(scope)
            if match is Match.FULL:
                key, peer = _route_key(route, scope), scope.get("state", {}).get("peer")
                if allowed(self.policy, key, peer):
                    break
                log.warning("refused %s %s", peer, key)
                return await self._deny(scope, send)
        await self.app(scope, receive, send)

    @staticmethod
    async def _deny(scope, send) -> None:
        if scope["type"] == "websocket":
            return await send({"type": "websocket.close", "code": 1008})
        await send({"type": "http.response.start", "status": 403,
                    "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(_DENIED)).encode())]})
        await send({"type": "http.response.body", "body": _DENIED})


def check_policy(app, policy: Mapping[str, frozenset[str]]) -> None:
    """Refuse to start when a route has no policy entry (a later piece added one) or an entry has no route."""
    keys = set()
    for route in app.routes:
        if isinstance(route, Mount):
            keys.add(f"MOUNT {route.path or '/'}")
        else:
            keys.update(f"{m} {route.path}" for m in (getattr(route, "methods", None) or {"WEBSOCKET"}) if m not in ("HEAD", "OPTIONS"))
    missing, stale = sorted(keys - policy.keys()), sorted(policy.keys() - keys)
    if missing or stale:
        raise ValueError(f"route policy does not match the routes: no entry for {missing or 'none'}; entry without a route {stale or 'none'}")


class _Server(uvicorn.Server):
    @contextlib.contextmanager
    def capture_signals(self):
        yield  # several servers share one process: serve_async owns the signals, because each server would replace the last one's handler


def _lifespan(app):
    """The lifespan context of the Starlette app under any ASGI wrappers (they keep it in `.app`); none for a bare ASGI callable."""
    while not hasattr(app, "router") and hasattr(app, "app"):
        app = app.app
    return app.router.lifespan_context(app) if hasattr(app, "router") else contextlib.nullcontext()


async def serve_async(app, listeners: list[Listener], policy: Mapping[str, frozenset[str]], *, complete: bool = True,
                      stop: asyncio.Event | None = None, on_ready: Callable[[dict[str, int]], None] | None = None) -> None:
    """Run every listener until `stop` is set (or SIGINT/SIGTERM, from the main thread). `on_ready` gets the bound ports."""
    if complete:
        check_policy(app, policy)
    stop = stop or asyncio.Event()
    if threading.current_thread() is threading.main_thread():
        for sig in (signal.SIGINT, signal.SIGTERM):
            asyncio.get_running_loop().add_signal_handler(sig, stop.set)
    tls = [ServerTls(l) for l in listeners]  # a missing or unreadable folder stops startup here with ValueError
    guarded = PolicyMiddleware(app, policy)
    servers = [_Server(server_config(guarded, l.host, l.port, http=mtls_protocol(l), ssl_context_factory=lambda c, d, t=t: t.context,
                                     lifespan="off", server_header=False, timeout_graceful_shutdown=5)) for l, t in zip(listeners, tls)]
    # The app's lifespan (tickers, watchers, purge loops) runs here, once: each uvicorn server has lifespan "off" because two of
    # them on one app would start it twice. A startup error escapes before any server exists, so nothing listens half-started.
    async with _lifespan(app):
        tasks = [asyncio.create_task(s.serve()) for s in servers]
        reloaders = [asyncio.create_task(t.reload_forever(reload_interval())) for t in tls]
        stopper = asyncio.create_task(stop.wait())
        try:
            while on_ready and not all(s.started for s in servers) and not any(t.done() for t in tasks):
                await asyncio.sleep(0.01)
            if on_ready and all(s.started for s in servers):
                on_ready({l.name: s.servers[0].sockets[0].getsockname()[1] for l, s in zip(listeners, servers)})
            await asyncio.wait([stopper, *tasks], return_when=asyncio.FIRST_COMPLETED)
        finally:
            for s in servers:
                s.should_exit = True
            for t in reloaders:
                t.cancel()
            stopper.cancel()
            done = await asyncio.gather(*tasks, *reloaders, stopper, return_exceptions=True)
            for r in done[len(tasks):]:  # the servers' own errors are raised below
                if isinstance(r, Exception):
                    log.error("tls listener task failed: %s", type(r).__name__)
    for t in tasks:
        if t.exception():
            raise t.exception()


def serve(app, listeners: list[Listener], policy: Mapping[str, frozenset[str]], *, complete: bool = True) -> None:
    asyncio.run(serve_async(app, listeners, policy, complete=complete))
