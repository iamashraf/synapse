"""200 simulated chat calls at once against the call-state app, in process, through a 40-call cap: no 5xx, the cap holds,
every call leaves its audit rows and ends once under a double hang-up, and the p95 stays inside a loose bound."""
import asyncio
import json
import time

import httpx
import pytest

from synapse.callstate.app import create_app
from synapse.callstate.limits import InMemoryCallLimiter

ORIGIN = "http://127.0.0.1:8800"
CALLS, CAP = 200, 40


class Dispatcher:
    def dispatch(self, agent_name, room, metadata):
        pass


class Peak(InMemoryCallLimiter):
    """Records the most live calls the limiter ever held: any snapshot of `_live` is a state it really had."""
    peak = 0

    def admit(self, *a, **kw):
        out = super().admit(*a, **kw)
        self.peak = max(self.peak, len(self._live))
        return out


@pytest.mark.slow
def test_200_parallel_calls_hold_the_cap_and_lose_no_audit_row(tmp_path, clock_bound):
    audit = tmp_path / "audit.jsonl"
    limiter = Peak(100000, 60.0, CAP, 1800.0, 100, CALLS, 600.0)
    app = create_app(dispatcher=Dispatcher(), audit_path=str(audit), state_db=str(tmp_path / "state.db"), limiter=limiter)
    latencies, statuses = [], []

    async def timed(c, method, url, **kw):
        t = time.perf_counter()
        r = await c.request(method, url, **kw)
        latencies.append(time.perf_counter() - t)
        statuses.append(r.status_code)
        return r

    async def one(c, i):
        while (r := await timed(c, "POST", "/calls", json={"channel": "chat"})).status_code == 429:
            await asyncio.sleep(0.01)  # back off and retry, as the call page does: every call gets a slot once one frees
        cid, key = r.json()["call_id"], {"X-Keypad-Token": r.json()["keypad_token"]}
        worker = {"Authorization": f"Bearer {app.state.calls[cid]['worker_token']}", "X-Caller-Sid": f"PA_{i}"}
        assert (await timed(c, "POST", f"/calls/{cid}/caller_joined", json={"sid": f"PA_{i}"}, headers=worker)).status_code == 200
        for n in range(2):
            assert (await timed(c, "POST", f"/calls/{cid}/messages", json={"text": f"hello {n}"}, headers=key)).status_code == 200
        assert (await timed(c, "GET", f"/calls/{cid}/state", headers=worker)).status_code == 200
        ends = await asyncio.gather(timed(c, "POST", f"/calls/{cid}/end", headers=key),
                                    timed(c, "POST", f"/calls/{cid}/end", headers=key))  # a double hang-up ends it once
        assert [e.status_code for e in ends] == [200, 200]
        return cid

    async def run():
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=ORIGIN,
                                         headers={"Origin": ORIGIN}, timeout=30 if clock_bound else None) as c:  # the bounded run must finish inside 60 s; the functional run waits as long as it takes
                return await asyncio.wait_for(asyncio.gather(*(one(c, i) for i in range(CALLS))), 60 if clock_bound else None)

    admitted = asyncio.run(run())
    assert not [s for s in statuses if s >= 500]
    assert set(statuses) <= {200, 429}
    assert len(set(admitted)) == CALLS and limiter.peak == CAP  # every call ran, every slot was used and never one more
    rows = [json.loads(line) for line in audit.read_text().splitlines()]  # every line whole: no interleaved writes
    for cid in admitted:
        mine = [r["action"] for r in rows if r["call_id"] == cid]
        assert mine.count("caller_joined") == 1 and mine.count("end") == 1, (cid, mine)
        assert app.state.calls[cid]["state"] == "ended"
        assert len(app.state.store.inbound_after(cid, 0)) == 2
    lat = sorted(latencies)
    assert not clock_bound or lat[int(len(lat) * 0.95)] < 5.0  # loose: the threadpool and one SQLite lock serialize, but nothing stalls
