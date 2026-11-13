"""Request body cap shared by the HTTP services."""
import re

from fastapi.responses import JSONResponse


class BodyLimit:
    """ASGI middleware: 413 when Content-Length says too much (before reading) or the body read is too long."""

    def __init__(self, app, limit: int, wide: tuple[re.Pattern, int] | None = None):
        self.app, self.limit, self.wide = app, limit, wide  # wide: (path pattern, larger cap) for the routes that need one

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        limit = self.wide[1] if self.wide and self.wide[0].fullmatch(scope["path"]) else self.limit
        length = dict(scope["headers"]).get(b"content-length")
        if length is not None and (not length.isdigit() or int(length) > limit):
            return await self._too_large(scope, receive, send)
        body, more = b"", True
        while more:
            message = await receive()
            if message["type"] != "http.request":
                return
            body += message.get("body", b"")
            more = message.get("more_body", False)
            if len(body) > limit:
                return await self._too_large(scope, receive, send)
        sent = False

        async def replay():
            nonlocal sent
            if not sent:
                sent = True
                return {"type": "http.request", "body": body, "more_body": False}
            return await receive()
        await self.app(scope, replay, send)

    @staticmethod
    async def _too_large(scope, receive, send):
        await JSONResponse({"detail": "request body too large"}, status_code=413)(scope, receive, send)
