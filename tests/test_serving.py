import logging
import threading
import time

import httpx
import uvicorn
from fastapi import FastAPI, Request

from synapse.serving import server_config


def test_forwarded_header_does_not_change_the_peer_address_under_uvicorn():
    app = FastAPI()

    @app.get("/who")
    def who(request: Request):
        return {"client": request.client.host}

    server = uvicorn.Server(server_config(app, "127.0.0.1", 0))  # ephemeral loopback port
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    try:
        deadline = time.monotonic() + 10
        while not server.started and time.monotonic() < deadline:
            time.sleep(0.02)
        assert server.started, "server did not start within 10 s"
        port = server.servers[0].sockets[0].getsockname()[1]
        r = httpx.get(f"http://127.0.0.1:{port}/who", headers={"X-Forwarded-For": "9.9.9.9"}, timeout=5.0)
        assert r.json() == {"client": "127.0.0.1"}
    finally:
        server.should_exit = True
        thread.join(timeout=10)
    assert not thread.is_alive()


def test_access_log_keeps_the_path_but_not_the_query_string(caplog):
    app = FastAPI()

    @app.get("/memory")
    def memory(q: str = ""):
        return {}

    server = uvicorn.Server(server_config(app, "127.0.0.1", 0))
    thread = threading.Thread(target=server.run, daemon=True)
    access = logging.getLogger("uvicorn.access")
    seen = []

    class Grab(logging.Handler):
        def emit(self, record):
            seen.append(record.getMessage())
    grab = Grab()
    access.addHandler(grab)  # uvicorn.access does not propagate, so caplog cannot see it
    thread.start()
    try:
        deadline = time.monotonic() + 10
        while not server.started and time.monotonic() < deadline:
            time.sleep(0.02)
        assert server.started, "server did not start within 10 s"
        port = server.servers[0].sockets[0].getsockname()[1]
        httpx.get(f"http://127.0.0.1:{port}/memory?q=SECRETWORD", timeout=5.0)
    finally:
        server.should_exit = True
        thread.join(timeout=10)
        access.removeHandler(grab)
    assert not thread.is_alive()
    assert any("GET /memory HTTP/1.1" in m and "200" in m for m in seen), seen
    assert not any("SECRETWORD" in m for m in seen), seen
