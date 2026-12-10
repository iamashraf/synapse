"""Races on in-memory shared state: the console event hub's fan-out, the rate limiters and the login lockout."""
import asyncio
import sys

import pytest

from race_util import race_ok
from synapse.callstate.limits import InMemoryCallLimiter
from synapse.console import events
from synapse.console.store import init, next_staff_id, tx
from synapse.console.throttle import LIMIT, RateLimit, Throttle

N = 8


# ---- event hub -----------------------------------------------------------------------------------------------

@pytest.fixture
def fast_switching():
    old = sys.getswitchinterval()
    sys.setswitchinterval(1e-6)  # a thread switch between taking an id and delivering it, on almost every line
    yield
    sys.setswitchinterval(old)


def test_hub_publishers_on_many_threads_reach_a_subscriber_in_id_order_without_a_loss(fast_switching):
    per, total = 40, N * 40

    async def main():
        hub = events.EventHub(None, None, queue_size=total + 10)
        sub, _, _ = hub.subscribe(None)
        loop = asyncio.get_running_loop()
        await loop.run_in_executor(None, lambda: race_ok(N, lambda i: [hub.publish("call.updated", {"id": f"c{i}", "n": n})
                                                                         for n in range(per)]))
        await asyncio.sleep(0)  # every delivery is queued on the loop by now; one pass runs them all
        return hub, [e.id for e in sub.drain()]

    for _ in range(20):
        hub, got = asyncio.run(main())
        assert got == list(range(1, total + 1))  # every event, once, in id order: a late id would be dropped by the subscriber
        assert [e.id for e in hub.ring] == got


# ---- limiters ------------------------------------------------------------------------------------------------

def test_rate_limit_admits_exactly_the_limit_under_a_race():
    for _ in range(20):
        rl = RateLimit(lambda: 100.0, limit=7, window=60)
        hits = race_ok(N * 2, lambda i: [rl.allow("k") for _ in range(5)])
        assert sum(sum(h) for h in hits) == 7
        assert rl.full("k")


def test_call_limiter_never_exceeds_the_concurrent_cap_or_double_counts():
    for _ in range(20):
        lim = InMemoryCallLimiter(rate_limit=1000, window=60.0, max_concurrent=5, max_seconds=600.0, max_clients=100,
                                  max_per_client=100, max_per_peer=100)
        refused = race_ok(N * 2, lambda i: lim.admit(f"client{i % 4}", 10.0, f"call{i:02d}"))
        assert sum(r is None for r in refused) == 5
        assert {r.reason for r in refused if r} == {"concurrent_cap"}
        assert len(lim._live) == 5 and sum(lim._per_client.values()) == 5
        admitted = [f"call{i:02d}" for i, r in enumerate(refused) if r is None]
        race_ok(len(admitted), lambda i: lim.release(admitted[i]))
        assert not lim._live and not lim._per_client


def test_escalation_ceiling_admits_exactly_the_ceiling_under_a_race():
    for _ in range(20):
        lim = InMemoryCallLimiter(rate_limit=1000, window=60.0, max_concurrent=100, max_seconds=600.0, max_clients=100,
                                  max_per_client=100, escalations_per_hour=100, escalations_global_hour=6)
        refused = race_ok(N * 2, lambda i: lim.admit_escalation(f"call{i:02d}", 10.0))
        assert sum(r is None for r in refused) == 6
        assert len(lim._global) == 6


# ---- login lockout and staff ids (SQLite, shared by threads and processes) -------------------------------------

def test_lockout_counts_every_concurrent_failure_and_locks_at_the_limit(tmp_path):
    path = init(tmp_path / "data")
    for r in range(5):
        th = Throttle(path, lambda: 1000.0)
        user = f"u{r}"
        race_ok(LIMIT - 1, lambda i: th.fail(user, "d"))
        assert th.retry_after(user, "d") == 0  # LIMIT-1 failures: not locked, none lost
        race_ok(3, lambda i: th.fail(user, "d"))  # one more crosses the limit; the others are not counted
        assert th.retry_after(user, "d") > 0


def test_staff_ids_are_unique_under_concurrent_creation(tmp_path):
    path = init(tmp_path / "data")

    def make(i):
        out = []
        for n in range(5):
            with tx(path) as c:
                out.append(next_staff_id(c, "agent"))
        return out
    ids = [x for part in race_ok(N, make) for x in part]
    assert len(set(ids)) == len(ids) == N * 5
    assert sorted(ids) == [f"agent-{n:04d}" for n in range(1, N * 5 + 1)]  # no gap either


# ---- console audit file --------------------------------------------------------------------------------------

def test_console_audit_threads_write_whole_lines_and_lose_none(tmp_path):
    import json
    from synapse.console.audit import JsonlAudit
    a = JsonlAudit(tmp_path / "audit" / "a.jsonl", lambda: 1000.0)
    race_ok(N, lambda i: [a.write(i, "x.y", f"r{n}", "ok") for n in range(25)])
    rows = [json.loads(line) for line in a.path.read_text().splitlines()]  # a torn or interleaved line would not parse
    assert sorted((r["actor"], r["resource"]) for r in rows) == sorted((i, f"r{n}") for i in range(N) for n in range(25))
    small = JsonlAudit(tmp_path / "audit" / "b.jsonl", lambda: 1000.0, max_bytes=600)  # rotating under load: every line still whole
    race_ok(N, lambda i: [small.write(i, "x.y", f"r{n}", "ok") for n in range(25)])
    for p in (small.path, small.path.with_name("b.jsonl.1")):
        for line in p.read_text().splitlines():
            json.loads(line)
