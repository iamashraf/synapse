"""Request body cap shared by the HTTP services."""
import asyncio
import re

from fastapi.responses import JSONResponse


class BodyLimit:
    """ASGI middleware: 413 when Content-Length says too much (before reading) or the body read is too long."""

    def __init__(self, app, limit: int, wide: tuple[re.Pattern, int] | None = None,
                 overrides: dict[tuple[str, str], int] | None = None, on_refused=None):
        """wide: (path pattern, larger cap) for the routes that need one, any method.
        overrides: {(method, path regex): limit} for routes that need more than `limit`.
        on_refused(match, size, headers): called when an override route refuses a body; size is the bytes seen so far."""
        self.app, self.limit, self.wide, self.on_refused = app, limit, wide, on_refused
        self.overrides = [(m, re.compile(p), n) for (m, p), n in (overrides or {}).items()]

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        limit, match = self.limit, None
        if self.wide and self.wide[0].fullmatch(scope["path"]):
            limit = self.wide[1]
        for method, pattern, n in self.overrides:
            if scope["method"] == method and (match := pattern.fullmatch(scope["path"])):
                limit = n
                break
        headers = dict(scope["headers"])
        length = headers.get(b"content-length")
        # a length of more than 12 digits is refused before int() sees it
        if length is not None and (not length.isdigit() or len(length) > 12 or int(length) > limit):
            await self._refused(match, int(length) if length.isdigit() and len(length) <= 12 else 0, headers)
            return await self._too_large(scope, receive, send)
        chunks, size, more = [], 0, True
        while more:
            message = await receive()
            if message["type"] != "http.request":
                return
            chunks.append(chunk := message.get("body", b""))
            size += len(chunk)
            more = message.get("more_body", False)
            if size > limit:
                await self._refused(match, size, headers)
                return await self._too_large(scope, receive, send)
        body = b"".join(chunks)
        sent = False

        async def replay():
            nonlocal sent
            if not sent:
                sent = True
                return {"type": "http.request", "body": body, "more_body": False}
            return await receive()
        await self.app(scope, replay, send)

    async def _refused(self, match, size, headers):
        if match and self.on_refused:
            await asyncio.to_thread(self.on_refused, match, size, headers)

    @staticmethod
    async def _too_large(scope, receive, send):
        await JSONResponse({"detail": "request body too large"}, status_code=413)(scope, receive, send)
