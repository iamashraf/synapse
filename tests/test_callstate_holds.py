"""How long each route holds call-state's one lock (P1) under the 200-call load, per route: p50 and p95 (lock-design B1.5, the
data for D6, D8 and D10). It runs on whichever store backend the test runs on, so the two can be compared. `pytest -s` prints
the table; HOLDS_OUT=<file> also writes it as JSON. The only assertion is the loose bound the load test already has."""
import asyncio
import contextvars
import json
import os
import re
import threading
import time

import httpx
import pytest

from synapse.callstate import store as store_mod
from synapse.callstate.app import create_app
from synapse.callstate.limits import InMemoryCallLimiter

ORIGIN = "http://127.0.0.1:8800"
CALLS, CAP = 200, 40
ROUTE = contextvars.ContextVar("route", default="background")


class TimedRLock:
    """An RLock that records each outermost hold (acquire to the last release) with the route that took it."""
    def __init__(self):
        self._lock, self._depth, self._t0, self._route = threading.RLock(), 0, 0.0, ""
        self.holds: list[tuple[str, float]] = []

    def acquire(self, blocking=True, timeout=-1):
        got = self._lock.acquire(blocking, timeout)
        if got:
            self._depth += 1
            if self._depth == 1:
                self._t0, self._route = time.perf_counter(), ROUTE.get()
        return got

    def release(self):
        self._depth -= 1
        if self._depth == 0:
            self.holds.append((self._route, time.perf_counter() - self._t0))
        self._lock.release()

    __enter__ = acquire

    def __exit__(self, *exc):
        self.release()

    def _is_owned(self):
        return self._lock._is_owned()


class Dispatcher:
    def dispatch(self, agent_name, room, metadata):
        pass


def tagged(app):
    """The ASGI app, with each request's route template in ROUTE (call ids folded): threadpool hops copy the context."""
    async def asgi(scope, receive, send):
        if scope["type"] == "http":
            ROUTE.set(scope["method"] + " " + re.sub(r"/calls/[^/]+", "/calls/{id}", scope["path"]))
        await app(scope, receive, send)
    return asgi


def pct(xs, p):
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(len(xs) * p))]


@pytest.mark.slow
def test_lock_hold_per_route_under_load(tmp_path, monkeypatch):
    timed_lock = TimedRLock()
    with monkeypatch.context() as m:  # Store's one lock (P1), for this app only
        m.setattr(store_mod.Store, "lock_factory", staticmethod(lambda: timed_lock))
        app = create_app(dispatcher=Dispatcher(), audit_path=str(tmp_path / "audit.jsonl"), state_db=str(tmp_path / "state.db"),
                         limiter=InMemoryCallLimiter(100000, 60.0, CAP, 1800.0, 100, CALLS, 600.0))
    timed_lock.holds.clear()  # startup is not a route
    statuses = []

    async def req(c, method, url, **kw):
        r = await c.request(method, url, **kw)
        statuses.append(r.status_code)
        return r

    async def one(c, i):
        while (r := await req(c, "POST", "/calls", json={"channel": "chat"})).status_code == 429:
            await asyncio.sleep(0.01)
        cid, key = r.json()["call_id"], {"X-Keypad-Token": r.json()["keypad_token"]}
        worker = {"Authorization": f"Bearer {app.state.calls[cid]['worker_token']}", "X-Caller-Sid": f"PA_{i}"}
        await req(c, "POST", f"/calls/{cid}/caller_joined", json={"sid": f"PA_{i}"}, headers=worker)
        if i % 4 == 0:  # a PIN check: scrypt under the lock (D8)
            await req(c, "POST", f"/calls/{cid}/verify", json={"customer_id": "C1001", "pin": "4821", "card_last4": "1111"}, headers=key)
        for n in range(2):
            await req(c, "POST", f"/calls/{cid}/messages", json={"text": f"hello {n}"}, headers=key)
        await req(c, "GET", f"/calls/{cid}/state", headers=worker)
        await asyncio.gather(req(c, "POST", f"/calls/{cid}/end", headers=key), req(c, "POST", f"/calls/{cid}/end", headers=key))

    async def run():
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=tagged(app)), base_url=ORIGIN,
                                         headers={"Origin": ORIGIN}, timeout=30) as c:
                await asyncio.wait_for(asyncio.gather(*(one(c, i) for i in range(CALLS))), 120)

    t0 = time.perf_counter()
    asyncio.run(run())
    wall = time.perf_counter() - t0
    by: dict[str, list[float]] = {}
    for route, s in timed_lock.holds:
        by.setdefault(route, []).append(s * 1000)
    table = {r: {"n": len(v), "p50_ms": round(pct(v, 0.5), 2), "p95_ms": round(pct(v, 0.95), 2), "max_ms": round(max(v), 2)}
             for r, v in sorted(by.items())}
    allv = [x for v in by.values() for x in v]
    table["ALL"] = {"n": len(allv), "p50_ms": round(pct(allv, 0.5), 2), "p95_ms": round(pct(allv, 0.95), 2), "max_ms": round(max(allv), 2)}
    backend = os.environ.get("STORE_BACKEND", "sqlite")
    print(f"\nP1 hold per route, backend={backend}, wall {wall:.1f}s, statuses {sorted(set(statuses))}")
    for r, v in table.items():
        print(f"  {r:55s} n={v['n']:5d} p50={v['p50_ms']:8.2f} p95={v['p95_ms']:8.2f} max={v['max_ms']:8.2f} ms")
    if out := os.environ.get("HOLDS_OUT"):
        with open(out, "a") as f:
            f.write(json.dumps({"backend": backend, "wall_s": round(wall, 2), "routes": table}) + "\n")
    assert not [s for s in statuses if s >= 500]
