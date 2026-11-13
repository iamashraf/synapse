"""Test helper: gives an ASGI app a transport peer and a listener port, as piece 15's TLS layer does in production."""


class Peer:
    """Pure ASGI wrapper. Sets scope["state"]["peer"], and scope["server"] = ("127.0.0.1", port) when port is given."""

    def __init__(self, app, peer: str | None, port: int | None = None):
        self.app, self.peer, self.port = app, peer, port

    async def __call__(self, scope, receive, send):
        if scope["type"] in ("http", "websocket"):
            scope["state"] = {**scope.get("state", {}), "peer": self.peer}
            if self.port is not None:
                scope["server"] = ("127.0.0.1", self.port)
        await self.app(scope, receive, send)
