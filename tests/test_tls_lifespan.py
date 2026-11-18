"""serve_async runs the app's lifespan once around the listeners (uvicorn's own is off: two servers share one app)."""
import asyncio
import os
import time
from contextlib import asynccontextmanager

import pytest
from fastapi import FastAPI

from synapse.callstate.__main__ import policy_for
from synapse.callstate.app import create_app
from synapse.tls.asgi import Listener, PolicyMiddleware, serve_async
from tests.test_callstate_store import FakeDispatcher
from tests.tlsutil import NOW, LiveServer, make_pki

POLICY = {"GET /healthz": frozenset({"*"})}


def lifespan_app(events: list[str], fail: bool = False) -> FastAPI:
    @asynccontextmanager
    async def lifespan(_):
        events.append("startup")
        if fail:
            raise RuntimeError("startup failed")
        try:
            yield
        finally:
            events.append("shutdown")

    app = FastAPI(openapi_url=None, docs_url=None, redoc_url=None, lifespan=lifespan)
    app.get("/healthz")(lambda: {"ok": True})
    return app


def listeners(tmp_path, n: int) -> list[Listener]:
    folder = tmp_path / "live" / "callstate-server"
    return [Listener(f"l{i}", "127.0.0.1", 0, folder, bool(i)) for i in range(n)]


@pytest.mark.parametrize("n", [1, 2])
def test_lifespan_starts_once_before_serving_and_stops_after(tmp_path, n):
    make_pki(tmp_path, NOW)
    events: list[str] = []
    with LiveServer(lifespan_app(events), listeners(tmp_path, n), POLICY):
        assert events == ["startup"]  # once, even with two servers on the app
    assert events == ["startup", "shutdown"]


def test_lifespan_runs_through_a_wrapped_app(tmp_path):
    """serve_stt hands over the mlx_audio app inside PolicyMiddleware."""
    make_pki(tmp_path, NOW)
    events: list[str] = []
    wrapped = PolicyMiddleware(lifespan_app(events), POLICY)
    with LiveServer(wrapped, listeners(tmp_path, 1), POLICY, complete=False):
        assert events == ["startup"]
    assert events == ["startup", "shutdown"]


def test_a_failing_startup_aborts_before_anything_listens(tmp_path):
    make_pki(tmp_path, NOW)
    events: list[str] = []
    ready: list[dict] = []
    with pytest.raises(RuntimeError, match="startup failed"):
        asyncio.run(asyncio.wait_for(  # the timeout turns "serves forever" (no fix) into a failure instead of a hang
            serve_async(lifespan_app(events, fail=True), listeners(tmp_path, 2), POLICY, on_ready=ready.append), 5))
    assert events == ["startup"] and ready == []


def test_the_escalation_ticker_runs_under_the_mtls_serve_path(tmp_path, monkeypatch):
    make_pki(tmp_path, NOW)
    staff = tmp_path / "staff"
    staff.write_text("stAffT0kenZ9xQ2mLpV7sWd4Yc8Zr1AbCdE\n")
    os.chmod(staff, 0o600)
    monkeypatch.setenv("STAFF_TOKEN_FILE", str(staff))
    monkeypatch.setenv("ESCALATION_HUMANS", "1")
    app = create_app(dispatcher=FakeDispatcher(), audit_path=str(tmp_path / "audit.jsonl"), state_db=str(tmp_path / "state.db"))
    ticks: list[int] = []
    app.state.escalation.tick = lambda: ticks.append(1)
    with LiveServer(app, listeners(tmp_path, 2), policy_for(app)):
        end = time.monotonic() + 5
        while not ticks and time.monotonic() < end:
            time.sleep(0.02)
        assert ticks, "the ticker never ticked"
    assert hasattr(app.state, "stop_ticker")
