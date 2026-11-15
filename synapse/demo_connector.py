"""Demo only: a local mock connector backend and the egress proxy that may reach it. Stdlib plus the repo's own egress module.

`python -m synapse.demo_connector mock`   fixed JSON on GET, 405 on every other method, no secrets, nothing read from the request.
`python -m synapse.demo_connector egress` the real egress proxy (Policy from EGRESS_ALLOW) with one change: the mock host, and only it,
may resolve to a private address (compose-internal). Every other allowed host still needs a public address. The allow-list is unchanged."""
import asyncio
import json
import logging
import os
import socket
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer

from synapse.egress.proxy import Policy, open_servers, resolve_public

HOST, PORT = "demo-crm", 8080
BODY = json.dumps({"branch": "Demo Branch", "hours": "Mon-Fri 09:00-17:00", "phone": "0000 000 000", "demo": True}).encode()


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(BODY)))
        self.end_headers()
        self.wfile.write(BODY)

    def deny(self):
        self.send_error(405)

    do_POST = do_PUT = do_DELETE = do_PATCH = do_HEAD = do_OPTIONS = deny

    def log_message(self, *a):
        pass


async def resolve(host: str, port: int) -> str:
    if host == HOST:
        return socket.gethostbyname(host)
    return await resolve_public(host, port)


async def egress(env=os.environ) -> None:
    servers = await open_servers(Policy.from_env(env), "0.0.0.0", int(env.get("EGRESS_PORT", "3128")), resolver=resolve)
    await asyncio.gather(*(s.serve_forever() for s in servers))


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    if sys.argv[1:] == ["mock"]:
        HTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
    elif sys.argv[1:] == ["egress"]:
        asyncio.run(egress())
    else:
        sys.exit("usage: python -m synapse.demo_connector mock|egress")
