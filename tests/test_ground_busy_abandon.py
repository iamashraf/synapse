"""Busy wait x abandoned search: a caller that leaves while waiting out a park, and a speculative ask that meets a park."""
import asyncio

import pytest
from test_knowledge_abandon import QUICK, SLOW, HeldClient, opened

from synapse.knowledge.ground import router as gr
from synapse.knowledge.ground.mapping import Unavailable
from synapse.knowledge.ground.provider import BUSY_WAITERS, CALLER_LEFT
from synapse.knowledge.settings import RetrievalSettings

ASK = gr.Ask(QUICK, "unverified", None, "shared", RetrievalSettings())
SPEC = gr.Ask(QUICK, "unverified", None, "shared", RetrievalSettings(), speculative=True)


def parked(p, now, seconds=2.0, reason="busy"):
    p.shed_until, p.shed_reason = now[0] + seconds, reason   # as _ask leaves it after a 429 busy / 503 overloaded
    return p


def ticking(now, slept):
    async def sleep(s):
        slept.append(s)
        now[0] += s
        await asyncio.sleep(0)
    return sleep


async def forever(_s):
    await asyncio.Event().wait()


def test_callers_that_leave_during_a_park_free_their_places_send_nothing_and_touch_no_breaker():
    now, slept, client = [100.0], [], HeldClient()
    p = parked(gr.RemoteProvider("p0", client, lambda: now[0], judges=True), now)

    async def go():
        p.sleep = forever
        mark = []
        token = CALLER_LEFT.set(mark)
        tasks = [asyncio.create_task(p.search(ASK, 4.0, [])) for _ in range(BUSY_WAITERS)]
        CALLER_LEFT.reset(token)
        for _ in range(5):
            await asyncio.sleep(0)
        assert p._waiters == BUSY_WAITERS
        mark.append(True)
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        assert all(t.cancelled() for t in tasks)
        assert p._waiters == 0 and client.started == [] and p.shed_until == 102.0
        assert p.breaker.state() == "closed" and p.breaker.failures == 0
        p.sleep = ticking(now, slept)
        return (await p.search(ASK, 4.0, []))[0].status   # the places came back
    assert asyncio.run(go()) == "ok" and slept == [2.0]


@pytest.mark.parametrize("left, blocked", [(True, False), (False, True)])
def test_a_probe_cancelled_in_its_retry_after_a_park_frees_the_next_probe_only_when_its_caller_left(left, blocked):
    now, slept, client = [0.0], [], HeldClient(1, {SLOW: 5.0})
    p = parked(opened(client, now), now, 1.0)

    async def go():
        p.sleep = ticking(now, slept)
        mark = []
        token = CALLER_LEFT.set(mark)
        probe = asyncio.create_task(p.search(gr.Ask(SLOW, "unverified", None, "shared", RetrievalSettings()), 4.0, []))
        CALLER_LEFT.reset(token)
        while not client.started:
            await asyncio.sleep(0.01)
        if left:
            mark.append(True)
        probe.cancel()
        await asyncio.gather(probe, return_exceptions=True)
        assert probe.cancelled() and p._waiters == 0 and slept == [1.0]
        return p.breaker.blocked()
    assert asyncio.run(go()) is blocked


def test_a_speculative_ask_that_meets_a_park_is_refused_at_once_and_takes_no_waiter_place():
    now, slept, client = [100.0], [], HeldClient()
    p = parked(gr.RemoteProvider("p0", client, lambda: now[0], judges=True), now)
    p.sleep = ticking(now, slept)
    with pytest.raises(Unavailable):
        asyncio.run(p.search(SPEC, 4.0, []))
    assert slept == [] and client.started == []
