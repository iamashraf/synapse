"""A busy provider (429 busy, 503 overloaded) is waited for inside the caller's deadline, once, by a bounded number of callers; otherwise it fails at once as before."""
import asyncio
import math

import pytest

from synapse.knowledge.ground import router as gr
from synapse.knowledge.ground.client import GroundClient
from synapse.knowledge.ground.config import load_grounding
from synapse.knowledge.ground.mapping import Unavailable
from synapse.knowledge.ground.provider import BUSY_WAITERS
from synapse.knowledge.settings import RetrievalSettings
from synapse.providers.secrets import ConfigError
from synapse.redteam.ground_fakes import FakeProvider, Reply

ASK = gr.Ask("how do I restart the worker", "unverified", None, "shared", RetrievalSettings())


@pytest.fixture
def fake():
    f = FakeProvider()
    yield f
    f.close()


def busy(retry_after="1") -> Reply:
    return Reply(429, {"error": "busy"}, headers={"Retry-After": retry_after})


def provider(fake, now, **kw) -> gr.RemoteProvider:
    return gr.RemoteProvider("ground", GroundClient(fake.url, "secret-token"), lambda: now[0], judges=True, **kw)


def ticking(fake, now, slept, then=Reply):
    """A sleep on the fake clock: it records the wait, moves the clock past it and lets the provider answer `then`."""
    async def sleep(s):
        slept.append(s)
        now[0] += s
        if then:
            fake.reply = then()
        await asyncio.sleep(0)
    return sleep


def park(p, fake, retry_after="2"):
    """A first caller with too little time for any wait gets busy at once and parks the provider for Retry-After."""
    fake.reply = busy(retry_after)
    with pytest.raises(Unavailable, match="busy"):
        asyncio.run(p.search(ASK, 1.0))


@pytest.mark.parametrize("reply", [busy("1"), Reply(503, {"error": "overloaded"}, headers={"Retry-After": "1"})])
def test_a_short_retry_after_inside_the_deadline_is_waited_and_retried_once(fake, reply):
    now, slept = [100.0], []
    p = provider(fake, now)
    p.sleep = ticking(fake, now, slept)
    fake.reply = reply
    assert asyncio.run(p.search(ASK, 4.0))[0].status == "ok"
    assert slept == [1.0] and len(fake.calls) == 2 and p.breaker.failures == 0 and p.breaker.state() == "closed"


@pytest.mark.parametrize("retry_after, deadline", [("5", 4.0), ("2", 3.0), ("6", 30.0)])   # past the deadline; no room left after it; over the 5 s cap
def test_a_wait_that_does_not_fit_fails_at_once_as_before(fake, retry_after, deadline):
    now, slept = [100.0], []
    p = provider(fake, now)
    p.sleep = ticking(fake, now, slept)
    fake.reply = busy(retry_after)
    with pytest.raises(Unavailable, match="^busy$"):
        asyncio.run(p.search(ASK, deadline))
    assert slept == [] and len(fake.calls) == 1 and p.shed_until == 100.0 + float(retry_after)


def test_a_caller_arriving_during_the_park_waits_for_its_end_then_is_answered(fake):
    now, slept = [100.0], []
    p = provider(fake, now)
    park(p, fake, "2")
    now[0] += 0.5
    p.sleep = ticking(fake, now, slept)
    assert asyncio.run(p.search(ASK, 4.0))[0].status == "ok"
    assert slept == [1.5] and len(fake.calls) == 2


def test_only_one_retry_a_second_busy_fails_and_the_breaker_stays_closed(fake):
    now, slept = [100.0], []
    p = provider(fake, now, breaker_threshold=1)
    p.sleep = ticking(fake, now, slept, then=None)   # still busy after the wait
    fake.reply = busy("1")
    with pytest.raises(Unavailable, match="^busy$"):
        asyncio.run(p.search(ASK, 4.0))
    assert slept == [1.0] and len(fake.calls) == 2 and p.breaker.failures == 0 and p.breaker.state() == "closed"


def test_a_caller_that_waited_on_arrival_does_not_wait_again(fake):
    now, slept = [100.0], []
    p = provider(fake, now)
    park(p, fake, "1")
    p.sleep = ticking(fake, now, slept, then=None)
    with pytest.raises(Unavailable, match="^busy$"):
        asyncio.run(p.search(ASK, 4.0))
    assert slept == [1.0] and len(fake.calls) == 2


def test_more_waiters_than_the_bound_fail_at_once(fake):
    now = [100.0]
    p = provider(fake, now)
    park(p, fake, "2")

    async def main():
        gate = asyncio.Event()

        async def sleep(s):
            await gate.wait()
            now[0] = max(now[0], p.shed_until)
        p.sleep = sleep
        tasks = [asyncio.create_task(p.search(ASK, 4.0)) for _ in range(BUSY_WAITERS + 1)]
        for _ in range(5):
            await asyncio.sleep(0)
        late = tasks[-1]
        assert late.done() and isinstance(late.exception(), Unavailable) and late.exception().reason == "busy"
        assert not any(t.done() for t in tasks[:-1])
        fake.reply = Reply()
        gate.set()
        return [r[0].status for r in await asyncio.gather(*tasks[:-1])]
    assert asyncio.run(main()) == ["ok"] * BUSY_WAITERS


def test_a_cancelled_waiter_ends_at_once_and_frees_its_place(fake):
    now, slept = [100.0], []
    p = provider(fake, now)
    park(p, fake, "2")

    async def main():
        async def forever(s):
            await asyncio.Event().wait()
        p.sleep = forever
        tasks = [asyncio.create_task(p.search(ASK, 4.0)) for _ in range(BUSY_WAITERS)]
        for _ in range(5):
            await asyncio.sleep(0)
        for t in tasks:
            t.cancel()
        for t in tasks:
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(t, 0.5)
        p.sleep = ticking(fake, now, slept)
        return (await p.search(ASK, 4.0))[0].status   # the places came back: this caller may wait
    assert asyncio.run(main()) == "ok" and slept == [2.0]


@pytest.mark.parametrize("header", ["-1", "abc", "inf", "nan", "1e9", "1.5", " 1"])
def test_a_retry_after_that_is_not_plain_seconds_is_the_default_wait(fake, header):
    now, slept = [100.0], []
    p = provider(fake, now)
    p.sleep = ticking(fake, now, slept)
    fake.reply = busy(header)
    assert asyncio.run(p.search(ASK, 4.0))[0].status == "ok" and slept == [1.0]


def test_a_huge_retry_after_fails_at_once(fake):
    now, slept = [100.0], []
    p = provider(fake, now)
    p.sleep = ticking(fake, now, slept)
    fake.reply = busy("99999")
    with pytest.raises(Unavailable, match="^busy$"):
        asyncio.run(p.search(ASK, 4.0))
    assert slept == [] and p.shed_until == 130.0   # the park keeps the client's 30 s cap


@pytest.mark.parametrize("hint", [float("nan"), float("inf"), -3.0])
def test_a_hostile_hint_from_the_client_parks_for_the_default_and_never_poisons_the_clock(fake, hint):
    now, slept = [100.0], []
    p = provider(fake, now)
    real = p.client.ground
    calls = []

    async def ground(*a, **kw):
        calls.append(1)
        if len(calls) == 1:
            raise Unavailable("busy", hint)
        return await real(*a, **kw)
    p.client.ground = ground
    p.sleep = ticking(fake, now, slept)
    assert asyncio.run(p.search(ASK, 4.0))[0].status == "ok" and slept == [1.0] and math.isfinite(p.shed_until)


def test_busy_wait_off_fails_at_once_as_before(fake):
    now, slept = [100.0], []
    p = provider(fake, now, busy_wait=False)
    p.sleep = ticking(fake, now, slept)
    fake.reply = busy("1")
    with pytest.raises(Unavailable, match="^busy$"):
        asyncio.run(p.search(ASK, 4.0))
    assert slept == [] and len(fake.calls) == 1


FILE = """
[providers.a]
url = "http://a.local:9000"
secret_file = "/x"
judges = true
{extra}

[[route]]
primary = "a"
"""


@pytest.mark.parametrize("extra, want", [("", True), ("busy_wait = false", False)])
def test_busy_wait_is_on_unless_the_entry_turns_it_off(tmp_path, extra, want):
    f = tmp_path / "grounding.toml"
    f.write_text(FILE.format(extra=extra))
    assert load_grounding(f).providers["a"].busy_wait is want


def test_busy_wait_must_be_a_boolean(tmp_path):
    f = tmp_path / "grounding.toml"
    f.write_text(FILE.format(extra='busy_wait = "yes"'))
    with pytest.raises(ConfigError, match="busy_wait"):
        load_grounding(f)
