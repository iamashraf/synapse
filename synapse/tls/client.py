"""Client side of mutual TLS: a context that follows the certificate on disk, and httpx transports that follow the context."""
import asyncio
import logging
import os
import ssl
import threading
import time
from pathlib import Path

import httpx

from synapse.errlog import task_failed
from synapse.tls.asgi import reload_interval
from synapse.serving import CLIENT_KEEPALIVE_S
from synapse.tls.files import TlsFolder, client_context

log = logging.getLogger("synapse.tls")
_LIMITS = httpx.Limits(keepalive_expiry=CLIENT_KEEPALIVE_S)  # the other limits stay httpx defaults
GRACE_SECONDS = 180.0  # httpx timeouts apply per phase: the longest request (a transcribe, 45 s per phase) can run past 60 s


class ClientTls:
    """The current client context. Rebuilt as a new object when the folder changes, checked at most every `interval` seconds."""

    def __init__(self, folder: Path, *, interval: float | None = None, peer: str | None = None) -> None:
        self.folder, self._peer = TlsFolder(folder), peer
        self.interval = reload_interval() if interval is None else interval
        self.version = 0
        self._lock = threading.Lock()
        self._fingerprint = self.folder.fingerprint()
        self._refused: tuple | None = None
        self._context = client_context(self.folder.path, peer=peer)
        self._checked = time.monotonic()

    @classmethod
    def from_env(cls, peer: str | None = None) -> "ClientTls":
        folder = os.environ.get("TLS_CLIENT_DIR")
        if not folder:
            raise ValueError("TLS_CLIENT_DIR is required")
        return cls(Path(folder), peer=peer)

    def context(self) -> ssl.SSLContext:
        return self.current()[0]

    def current(self) -> tuple[ssl.SSLContext, int]:
        """The context and its version, read together: a reload between two reads would pin the old certificate."""
        with self._lock:
            if time.monotonic() - self._checked >= self.interval:
                self._checked = time.monotonic()
                self._reload()
            return self._context, self.version

    def _reload(self) -> None:
        fingerprint = self.folder.fingerprint()
        if fingerprint == self._fingerprint or fingerprint == self._refused:
            return
        try:
            self._context = client_context(self.folder.path, peer=self._peer)
        except ValueError as e:
            self._refused = fingerprint
            log.warning("tls reload refused for client %s: %s", self.folder.path.name, e)
            return
        self._fingerprint, self._refused = fingerprint, None
        self.version += 1


class RotatingTransport(httpx.BaseTransport):
    def __init__(self, tls: ClientTls, *, grace: float = GRACE_SECONDS) -> None:
        self._tls, self._grace = tls, grace
        self._ctx, self._version = tls.current()
        self._inner = self._make(self._ctx)
        self._swap = threading.Lock()  # two threads seeing one reload build one transport and close the old once

    @staticmethod
    def _make(ctx: ssl.SSLContext) -> httpx.BaseTransport:
        return httpx.HTTPTransport(verify=ctx, limits=_LIMITS)

    def _current(self) -> httpx.BaseTransport:
        with self._swap:
            ctx, version = self._tls.current()
            if version != self._version:
                old, self._inner = self._inner, self._make(ctx)
                self._version = version
                timer = threading.Timer(self._grace, old.close)
                timer.daemon = True
                timer.start()
            return self._inner

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        return self._current().handle_request(request)

    def close(self) -> None:
        self._inner.close()


class AsyncRotatingTransport(httpx.AsyncBaseTransport):
    def __init__(self, tls: ClientTls, *, grace: float = GRACE_SECONDS) -> None:
        self._tls, self._grace = tls, grace
        self._ctx, self._version = tls.current()
        self._inner = self._make(self._ctx)
        self._closing: set[asyncio.Task] = set()  # a task with no reference can be collected before it finishes

    @staticmethod
    def _make(ctx: ssl.SSLContext) -> httpx.AsyncBaseTransport:
        return httpx.AsyncHTTPTransport(verify=ctx, limits=_LIMITS)

    def _current(self) -> httpx.AsyncBaseTransport:  # no swap lock: it runs on the one loop thread with no await
        ctx, version = self._tls.current()
        if version != self._version:
            old, self._inner = self._inner, self._make(ctx)
            self._version = version
            asyncio.get_running_loop().call_later(self._grace, self._close_later, old)
        return self._inner

    def _close_later(self, old: httpx.AsyncBaseTransport) -> None:
        task = asyncio.ensure_future(old.aclose())
        self._closing.add(task)
        task.add_done_callback(self._closing.discard)
        task.add_done_callback(task_failed("tls client old context close"))

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        return await self._current().handle_async_request(request)

    async def aclose(self) -> None:
        await self._inner.aclose()
