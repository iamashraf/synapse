"""A search whose caller is gone ends at once (the slot, the provider request and nothing cached), and a speculative ask never waits for a slot."""
import asyncio
import hmac
import json
import logging
import socket
import threading
import time
from contextlib import contextmanager

import httpx
import pytest
import uvicorn

from synapse import serving
from synapse.knowledge.app import CALLER_GONE_MARGIN_S, create_app
from synapse.knowledge.docstore import DocStore
from synapse.knowledge.ground import mapping
from synapse.knowledge.ground import router as gr
from synapse.knowledge.ground.config import Route
from synapse.knowledge.ground.mapping import Unavailable
from synapse.knowledge.settings import RetrievalSettings
from synapse.redteam.ground_fakes import CAPS, body, count_words

SLOW, QUICK = "slow question about fees", "quick question about fees"


class HeldClient:
    """An in-process GroundClient: a ground() for a query in `holds` sleeps that long first; each start, end and cancel is noted."""

    def __init__(self, concurrency: int = 1, holds: dict[str, float] | None = None):
        self.caps = {**CAPS, "limits": {**CAPS["limits"], "max_concurrency": concurrency}}
        self.holds, self.started, self.cancelled, self.finished = holds or {}, [], [], []

    async def capabilities(self, budget_s):
        return self.caps

    async def ground(self, query, tier, agent, deadline_s, *, top_k, tags, as_of, prefix, include_superseded=False, max_evidence_chars=None):
        self.started.append(query)
        try:
            await asyncio.sleep(self.holds.get(query, 0.0))
        except asyncio.CancelledError:
            self.cancelled.append((query, time.monotonic()))
            raise
        self.finished.append(query)
        return mapping.parse(json.dumps(body()).encode(), frozenset(mapping.labels_for(tier, agent)), top_k, False, prefix)

    async def aclose(self):
        pass


class FakeCallState:
    def get_state(self, call_id, token, caller_sid=""):
        if not hmac.compare_digest(token.encode(), f"tok-{call_id}".encode()):
            raise PermissionError
        return {"state": "unverified"}


def router(client: HeldClient) -> gr.GroundRouter:
    return gr.GroundRouter({"p0": gr.RemoteProvider("p0", client, judges=True)}, [Route(primary="p0")])


def app(tmp_path, ground):
    store = DocStore(*(tmp_path / d for d in ("docs", "drafts", "approved", "withdrawn")))
    return create_app(ground, count_words, callstate=FakeCallState(), settings={}, docstore=store, tracer_provider=False)


@contextmanager
def live(tmp_path, ground):
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    server = uvicorn.Server(serving.server_config(app(tmp_path, ground), "127.0.0.1", port, log_level="warning"))
    t = threading.Thread(target=server.run, daemon=True)
    t.start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(0.05)
    assert server.started
    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        server.should_exit = True
        t.join(10)


def post(base, call, query, timeout=5.0, **extra):
    return httpx.post(f"{base}/search", json={"call_id": call, "query": query, "tier": "unverified", **extra},
                      headers={"Authorization": f"Bearer tok-{call}"}, timeout=timeout)


def abandon(base, call, query) -> float:
    """Posts and walks away at 0.2 s; the monotonic time the client closed its connection."""
    with pytest.raises(httpx.ReadTimeout):
        post(base, call, query, timeout=0.2)
    return time.monotonic()


def test_a_caller_that_leaves_frees_the_slot_at_once_and_the_next_search_gets_it(tmp_path, caplog):
    client = HeldClient(1, {SLOW: 5.0})
    ground = router(client)
    p = ground.providers["p0"]
    with caplog.at_level(logging.INFO, logger="synapse.knowledge"), live(tmp_path, ground) as base:
        closed = abandon(base, "a", SLOW)
        time.sleep(0.1)
        assert client.cancelled and client.cancelled[0][0] == SLOW and client.cancelled[0][1] - closed < 0.1   # the provider request ends with the client
        r = post(base, "b", QUICK, budget_ms=700)   # 0.5 s for the provider: behind an orphan this was a 503 no_time
        assert r.status_code == 200 and r.json()["status"] == "ok"
    assert client.finished == [QUICK]
    assert p.breaker.state() == "closed" and p.breaker.failures == 0 and p.shed_until == 0.0   # a gone caller is no provider fault
    assert all(SLOW.casefold() not in k[-1] for k in ground._cache)   # nothing of the cancelled search is cached
    gone = [r.getMessage() for r in caplog.records if "status=client_gone" in r.getMessage()]
    assert len(gone) == 1 and "call_id=a " in gone[0] and "question" not in caplog.text


def test_one_callers_leaving_never_cancels_another_calls_search(tmp_path):
    client = HeldClient(2, {SLOW: 5.0, QUICK: 0.6})
    ground = router(client)
    got = []
    with live(tmp_path, ground) as base:
        t = threading.Thread(target=lambda: got.append(post(base, "b", QUICK)))
        t.start()
        abandon(base, "a", SLOW)
        t.join(5)
    assert got[0].status_code == 200 and [q for q, _ in client.cancelled] == [SLOW] and client.finished == [QUICK]


# ---- the speculative flag ----

ASK = gr.Ask(QUICK, "unverified", None, "shared", RetrievalSettings())
SPEC = gr.Ask(QUICK, "unverified", None, "shared", RetrievalSettings(), speculative=True)


def held_slot(client, second: gr.Ask):
    """(the second ask's outcome, seconds it took) while a real search of SLOW holds the one slot."""
    p = gr.RemoteProvider("p0", client, judges=True)

    async def go():
        first = asyncio.create_task(p.search(gr.Ask(SLOW, "unverified", None, "shared", RetrievalSettings()), 3.0))
        while not client.started:
            await asyncio.sleep(0.01)
        began = time.monotonic()
        try:
            out = await p.search(second, 3.0)
        except Unavailable as e:
            out = e
        took = time.monotonic() - began
        await first
        return out, took
    out, took = asyncio.run(go())
    return p, out, took


def test_a_speculative_ask_that_finds_the_slot_taken_is_busy_at_once_and_touches_no_breaker():
    p, out, took = held_slot(HeldClient(1, {SLOW: 0.5}), SPEC)
    assert isinstance(out, Unavailable) and out.reason == "busy" and took < 0.05
    assert p.breaker.state() == "closed" and p.breaker.failures == 0 and p.shed_until == 0.0   # not the provider's 429: no rest for the real one


def test_a_real_ask_still_waits_its_turn_for_the_slot():
    client = HeldClient(1, {SLOW: 0.4})
    p, out, took = held_slot(client, ASK)
    assert out[0].status == "ok" and 0.3 < took and client.finished == [SLOW, QUICK]


def test_a_speculative_ask_with_a_free_slot_runs_as_any_other():
    client = HeldClient(1)
    out = asyncio.run(gr.RemoteProvider("p0", client, judges=True).search(SPEC, 1.0))
    assert out[0].status == "ok" and client.finished == [QUICK]


def test_an_ask_is_real_unless_marked():
    assert ASK.speculative is False


class Stub:
    mode = "routed"

    def __init__(self):
        self.asks = []

    async def search(self, ask, remaining_s):
        self.asks.append(ask)
        return gr.Served(gr.SearchResult("not_in_context", 0.0, []), "stub")

    def route_name(self, ask):
        return "-"

    def caps_loaded(self):
        return {}

    async def aclose(self):
        pass


@pytest.mark.parametrize("value,status,seen", [(None, 200, False), (False, 200, False), (True, 200, True), ("yes", 422, None), (1, 422, None)])
def test_the_body_flag_reaches_the_ask_and_only_a_boolean_is_taken(tmp_path, value, status, seen):
    from fastapi.testclient import TestClient
    stub = Stub()
    extra = {} if value is None else {"speculative": value}
    r = TestClient(app(tmp_path, stub)).post("/search", json={"call_id": "u", "query": "fees", "tier": "unverified", **extra},
                                             headers={"Authorization": "Bearer tok-u"})
    assert r.status_code == status
    assert [a.speculative for a in stub.asks] == ([] if seen is None else [seen])


def test_a_search_cancelled_while_the_capabilities_load_leaves_them_loaded():
    class SlowCaps(HeldClient):
        async def capabilities(self, budget_s):
            await asyncio.sleep(0.2)
            return self.caps
    client = SlowCaps(1)
    p = gr.RemoteProvider("p0", client, judges=True)

    async def go():
        first = asyncio.create_task(p.search(ASK, 3.0))
        await asyncio.sleep(0.05)
        first.cancel()
        await asyncio.sleep(0.3)
        return await p.search(ASK, 3.0)
    assert asyncio.run(go())[0].status == "ok" and p.caps is not None


def test_a_speculative_busy_never_falls_through_to_a_fallback():
    primary, second = HeldClient(1, {SLOW: 0.5}), HeldClient(1)
    r = gr.GroundRouter({"p0": gr.RemoteProvider("p0", primary, judges=True), "p1": gr.RemoteProvider("p1", second, judges=True)},
                        [Route(primary="p0", fallback=["p1"])])

    async def go():
        first = asyncio.create_task(r.search(gr.Ask(SLOW, "unverified", None, "shared", RetrievalSettings()), 3.0))
        while not primary.started:
            await asyncio.sleep(0.01)
        with pytest.raises(Unavailable) as e:
            await r.search(SPEC, 3.0)
        await first
        return e.value.reason
    assert asyncio.run(go()) == "busy" and second.started == []   # the 503 says busy, so the worker makes the turn's own search


def test_a_worker_search_task_cancelled_mid_request_cancels_the_provider_request(tmp_path):
    """What handoff_presearch.drop() and a cancelled early search do: the worker's own client, its task cancelled."""
    from synapse.workers.knowledge_client import KnowledgeClient
    client = HeldClient(1, {SLOW: 5.0})
    with live(tmp_path, router(client)) as base:
        async def go():
            k = KnowledgeClient("a", "tok-a", agent="", base_url=base)
            task = asyncio.create_task(k.search(SLOW))
            await asyncio.sleep(0.3)
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            closed = time.monotonic()
            await asyncio.sleep(0.2)
            await k.aclose()
            return closed
        closed = asyncio.run(go())
    assert [q for q, _ in client.cancelled] == [SLOW] and client.cancelled[0][1] - closed < 0.1


# ---- a breaker probe the caller left: freed at once; a timed-out one keeps its cooldown ----

def opened(client, now):
    """A provider whose breaker opened and whose cooldown has passed: the next ask is the probe."""
    p = gr.RemoteProvider("p0", client, lambda: now[0], judges=True, breaker_threshold=1, breaker_cooldown_s=10.0)
    p.breaker.failure()
    now[0] = 11.0
    return p


async def probe_left(p, client, left: bool):
    """Starts the probe on SLOW and cancels it, marked as left by its caller or not (the cancel a worker timeout makes)."""
    from synapse.knowledge.ground.provider import CALLER_LEFT
    mark = []
    token = CALLER_LEFT.set(mark)
    probe = asyncio.create_task(p.search(gr.Ask(SLOW, "unverified", None, "shared", RetrievalSettings()), 3.0))
    CALLER_LEFT.reset(token)
    while not client.started:
        await asyncio.sleep(0.01)
    if left:
        mark.append(True)
    probe.cancel()
    await asyncio.gather(probe, return_exceptions=True)


def test_a_probe_its_caller_left_frees_the_next_probe_at_once():
    now, client = [0.0], HeldClient(1, {SLOW: 5.0})
    p = opened(client, now)

    async def go():
        await probe_left(p, client, True)
        return await p.search(ASK, 3.0)
    assert asyncio.run(go())[0].status == "ok" and p.breaker.state() == "closed"


def test_a_probe_cancelled_without_its_caller_leaving_keeps_the_cooldown():
    now, client = [0.0], HeldClient(1, {SLOW: 5.0})
    p = opened(client, now)
    asyncio.run(probe_left(p, client, False))
    assert p.breaker.blocked()


def test_a_probe_that_timed_out_counts_and_keeps_the_cooldown():
    class TimesOut(HeldClient):
        async def ground(self, *a, **kw):
            raise Unavailable("timeout")
    now = [0.0]
    p = opened(TimesOut(1), now)
    with pytest.raises(Unavailable):
        asyncio.run(p.search(ASK, 3.0))
    assert p.breaker.blocked() and p.breaker.failures == 2


def test_after_a_freed_probe_still_one_probe_at_a_time():
    now, client = [0.0], HeldClient(2, {SLOW: 5.0})
    p = opened(client, now)

    async def go():
        await probe_left(p, client, True)
        second = asyncio.create_task(p.search(gr.Ask(SLOW, "unverified", None, "shared", RetrievalSettings()), 3.0))
        while len(client.started) < 2:
            await asyncio.sleep(0.01)
        with pytest.raises(Unavailable) as e:
            await p.search(ASK, 3.0)
        second.cancel()
        await asyncio.gather(second, return_exceptions=True)
        return e.value.reason
    assert asyncio.run(go()) == "breaker_open"


@pytest.mark.parametrize("budget_ms,wait,freed", [(None, 0.2, True), (400, 0.4 - CALLER_GONE_MARGIN_S / 2, False)], ids=["left_early", "left_within_the_margin_of_its_timeout"])
def test_over_http_only_a_caller_that_left_before_its_own_timeout_frees_the_probe(tmp_path, budget_ms, wait, freed):
    """A disconnect at the worker's own wait (budget_ms) is its timeout, not a caller that left."""
    now, client = [0.0], HeldClient(1, {SLOW: 5.0})
    p = opened(client, now)
    ground = gr.GroundRouter({"p0": p}, [Route(primary="p0")], lambda: now[0])
    extra = {} if budget_ms is None else {"budget_ms": budget_ms}
    with live(tmp_path, ground) as base:
        with pytest.raises(httpx.ReadTimeout):
            post(base, "a", SLOW, timeout=wait, **extra)
        time.sleep(0.1)
    assert client.cancelled and p.breaker.blocked() is not freed
