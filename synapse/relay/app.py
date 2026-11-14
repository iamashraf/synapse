"""Write-only trace relay: the one process that holds the Langfuse ingest key, and forwards OTLP span batches to one fixed URL.

Traceability exemption: this is a write-only pipe that never reads span content, so it has no call id to log.
"""
import base64
import json
import logging
import os
import time
from pathlib import Path

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from synapse.bodylimit import BodyLimit
from synapse.providers.secrets import read_secret_file

log = logging.getLogger("synapse.relay")
PROTOBUF = b"application/x-protobuf"


class KeyFile:
    """Two lines: public key, secret key. Re-read when the file's mtime or size changes, so a rotation needs no restart."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self._stamp = None
        self._keys = self._read()  # a bad file stops startup here, naming the path

    def _stat(self) -> tuple[int, int]:
        st = os.stat(self.path)
        return st.st_mtime_ns, st.st_size

    def _read(self) -> tuple[str, str]:
        stamp = self._stat() if self.path.exists() else None
        lines = read_secret_file(str(self.path), entry="langfuse_ingest").reveal().splitlines()  # raises ConfigError, a ValueError
        keys = [x.strip() for x in lines if x.strip()]
        if len(keys) != 2:
            raise ValueError(f"key file {self.path}: must hold two lines, the public key then the secret key")
        self._stamp = stamp
        return keys[0], keys[1]

    def current(self) -> tuple[str, str]:
        try:
            if self._stat() != self._stamp:
                self._keys = self._read()
        except (ValueError, OSError) as e:  # a half-written rotation keeps the working key
            log.warning(json.dumps({"event": "relay", "decision": "key_reload_failed", "reason": type(e).__name__}))
            self._stamp = None if not self.path.exists() else self._stat()
        return self._keys


class _Bucket:
    def __init__(self, capacity: float, per_second: float, now: float):
        self.capacity, self.per_second, self.level, self.at = capacity, per_second, capacity, now

    def take(self, cost: float, now: float) -> bool:
        self.level = min(self.capacity, self.level + (now - self.at) * self.per_second)
        self.at = now
        if cost > self.level:
            return False
        self.level -= cost
        return True


class _Gate:
    """Pure ASGI, in front of the body limit: content type, encoding, per-identity limits, in-flight cap. None reads the body."""

    def __init__(self, app, *, max_body, max_inflight, rate, burst, bytes_per_minute, clock):
        self.app, self.max_body, self.max_inflight, self.clock = app, max_body, max_inflight, clock
        self.rate, self.burst, self.bytes_per_minute = rate, burst, bytes_per_minute
        self.requests: dict[str, _Bucket] = {}
        self.bytes: dict[str, _Bucket] = {}
        self.inflight = 0

    def _refuse(self, scope, identity, status, reason, text, headers=None):
        log.info(json.dumps({"event": "relay", "decision": "refused", "reason": reason, "identity": identity}))
        return JSONResponse({"detail": text}, status_code=status, headers=headers)

    def _limited(self, identity: str, length: int) -> bool:
        now = self.clock()
        r = self.requests.setdefault(identity, _Bucket(self.burst, self.rate, now))
        b = self.bytes.setdefault(identity, _Bucket(self.bytes_per_minute, self.bytes_per_minute / 60, now))
        return not (r.take(1, now) and b.take(min(length, self.bytes_per_minute), now))

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["method"] != "POST" or scope["path"] != "/v1/traces":
            return await self.app(scope, receive, send)
        identity = scope.get("state", {}).get("peer") or "unknown"
        headers = scope["headers"]
        names = [k for k, _ in headers]
        verdict = None
        if [v for k, v in headers if k == b"content-type"] != [PROTOBUF]:
            verdict = self._refuse(scope, identity, 415, "content_type", "content type must be application/x-protobuf")
        elif b"content-encoding" in names:
            verdict = self._refuse(scope, identity, 415, "content_encoding", "content encoding is not accepted")
        else:
            length = next((v for k, v in headers if k == b"content-length"), b"")
            # a body with no length (chunked) is charged the largest size it may have
            if self._limited(identity, int(length) if length.isdigit() else self.max_body):
                verdict = self._refuse(scope, identity, 429, "rate_limited", "too many requests", {"Retry-After": "1"})
            elif self.inflight >= self.max_inflight:
                verdict = self._refuse(scope, identity, 503, "busy", "busy", {"Retry-After": "1"})
        if verdict:
            return await verdict(scope, receive, send)
        self.inflight += 1
        try:
            await self.app(scope, receive, send)
        finally:
            self.inflight -= 1


def create_app(upstream: str, key: KeyFile, *, transport: httpx.AsyncBaseTransport | None = None, max_body: int = 4 * 1024 * 1024,
               max_inflight: int = 32, timeout: float = 5.0, rate: float = 50, burst: float = 100,
               bytes_per_minute: int = 64 * 1024 * 1024, clock=time.monotonic) -> FastAPI:
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    target = f"{upstream}/api/public/otel/v1/traces"
    client = httpx.AsyncClient(transport=transport, timeout=timeout, follow_redirects=False)

    @app.get("/healthz")
    async def healthz():
        return {"status": "ok"}

    @app.post("/v1/traces")
    async def traces(request: Request):
        identity = request.scope.get("state", {}).get("peer") or "unknown"
        public, secret = key.current()
        auth = base64.b64encode(f"{public}:{secret}".encode()).decode()
        try:
            req = client.build_request("POST", target, content=await request.body(), headers={
                "Content-Type": "application/x-protobuf", "x-langfuse-ingestion-version": "4", "Authorization": f"Basic {auth}"})
            resp = await client.send(req, stream=True)  # streamed so the upstream body is never read
            await resp.aclose()
            ok = resp.is_success
            reason = f"upstream_{resp.status_code}"
        except httpx.HTTPError as e:
            ok, reason = False, type(e).__name__
        if ok:
            return {}
        log.warning(json.dumps({"event": "relay", "decision": "failed", "reason": reason, "identity": identity}))
        return JSONResponse({"detail": "upstream unavailable"}, status_code=502)

    app.add_middleware(BodyLimit, limit=max_body)
    app.add_middleware(_Gate, max_body=max_body, max_inflight=max_inflight, rate=rate, burst=burst,
                       bytes_per_minute=bytes_per_minute, clock=clock)
    return app
