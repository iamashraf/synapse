import threading
import time

from synapse.callstate.limits import InMemoryCallLimiter, Refusal


def limiter(rate=3, window=60.0, cap=100, max_seconds=1800.0, max_clients=10000, per_client=100):
    return InMemoryCallLimiter(rate, window, cap, max_seconds, max_clients, per_client)


def test_rate_limit_admits_up_to_limit_then_refuses():
    lim = limiter(rate=3)
    assert [lim.admit("a", 0.0, f"c{i}") for i in range(3)] == [None] * 3
    assert lim.admit("a", 0.0, "c3") == Refusal("rate_limit", 60.0)


def test_rate_limit_window_slides():
    lim = limiter(rate=2)
    lim.admit("a", 0.0, "c0")
    lim.admit("a", 10.0, "c1")
    assert lim.admit("a", 20.0, "c2") == Refusal("rate_limit", 40.0)  # oldest leaves at 60
    assert lim.admit("a", 59.9, "c2").retry_after < 0.2
    assert lim.admit("a", 60.0, "c2") is None
    assert lim.admit("a", 60.0, "c3") == Refusal("rate_limit", 10.0)  # now 10.0 and 60.0 are in the window


def test_refused_attempts_do_not_extend_the_window():
    lim = limiter(rate=1)
    lim.admit("a", 0.0, "c0")
    for t in (10.0, 30.0, 59.0):
        assert lim.admit("a", t, "x") is not None
    assert lim.admit("a", 60.0, "c1") is None


def test_clients_are_limited_separately():
    lim = limiter(rate=1)
    assert lim.admit("a", 0.0, "c0") is None
    assert lim.admit("a", 0.0, "c1") is not None
    assert lim.admit("b", 0.0, "c2") is None


def test_concurrent_cap_refuses_when_full_and_frees_on_release():
    lim = limiter(cap=2)
    assert lim.admit("a", 0.0, "c0") is None
    assert lim.admit("b", 1.0, "c1") is None
    assert lim.admit("c", 2.0, "c2") == Refusal("concurrent_cap", 1798.0)
    lim.release("c0")
    lim.release("unknown")  # releasing twice or a stranger is harmless
    assert lim.admit("c", 3.0, "c2") is None


def test_cap_refusal_does_not_count_against_the_rate():
    lim = limiter(rate=1, cap=1)
    lim.admit("a", 0.0, "c0")
    assert lim.admit("b", 1.0, "c1").reason == "concurrent_cap"
    lim.release("c0")
    assert lim.admit("b", 2.0, "c1") is None


def test_stale_call_frees_its_slot_after_max_seconds():
    lim = limiter(cap=1, max_seconds=100.0)
    lim.admit("a", 0.0, "c0")
    assert lim.admit("b", 99.0, "c1") is not None
    assert lim.admit("b", 100.0, "c1") is None


def test_client_at_its_live_call_cap_is_refused_and_others_are_not():
    lim = limiter(per_client=2, max_seconds=100.0)
    assert [lim.admit("a", float(i), f"c{i}") for i in range(2)] == [None, None]
    assert lim.admit("a", 2.0, "c2") == Refusal("client_cap", 98.0)  # frees when its oldest call hits max_seconds
    assert lim.admit("b", 2.0, "c3") is None
    lim.release("c0")
    assert lim.admit("a", 3.0, "c2") is None


def test_full_client_table_sends_new_clients_to_one_shared_overflow_bucket():
    lim = limiter(rate=2, max_clients=2)
    assert lim.admit("a", 0.0, "c0") is None
    assert lim.admit("b", 1.0, "c1") is None
    assert lim.admit("c", 2.0, "c2") is None  # overflow bucket: new clients share it
    assert lim.admit("d", 3.0, "c3") is None
    assert lim.admit("e", 4.0, "c4").reason == "rate_limit"  # the shared bucket holds the normal per-client rate
    assert lim.admit("a", 5.0, "c5") is None  # a known client is unaffected
    assert len(lim._clients) == 3  # two known clients plus the overflow bucket, however many callers arrive


def test_overflow_bucket_has_the_per_client_live_cap():
    lim = limiter(max_clients=1, per_client=1)
    assert lim.admit("a", 0.0, "c0") is None
    assert lim.admit("x", 1.0, "c1") is None
    assert lim.admit("y", 2.0, "c2").reason == "client_cap"


def test_overflow_bucket_frees_when_idle_and_the_table_recovers():
    lim = limiter(max_clients=1)
    lim.admit("a", 0.0, "c0")
    lim.admit("x", 1.0, "c1")
    assert lim.admit("y", 61.0, "c2") is None  # every window has emptied, so y is a real client again
    assert list(lim._clients) == ["y"]


def test_idle_client_state_is_dropped():
    lim = limiter()
    for i in range(50):
        lim.admit(f"k{i}", 0.0, f"c{i}")
    lim.admit("late", 60.0, "z")
    assert list(lim._clients) == ["late"]


class SlowLive(dict):
    """A live-call table whose size check yields, so threads interleave between the cap check and the record."""

    gate = None  # a Barrier: every thread reads the size before any thread records, so the race is forced

    def __len__(self):
        n = super().__len__()
        if self.gate:
            self.gate.wait(10)
        else:
            time.sleep(0.002)  # the caller now holds a stale size
        return n


class NoLock:
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def hammer(lim, threads=40, forced=False):
    lim._live = SlowLive()
    if forced:
        lim._live.gate = threading.Barrier(threads)
    results = []
    ts = [threading.Thread(target=lambda i=i: results.append(lim.admit(f"k{i}", 0.0, f"c{i}"))) for i in range(threads)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    return results.count(None)


def test_admit_is_thread_safe():
    assert hammer(limiter(rate=1000, cap=10)) == 10


def test_the_thread_test_fails_without_the_lock():
    lim = limiter(rate=1000, cap=10)
    lim._lock = NoLock()
    assert hammer(lim, forced=True) == 40  # all 40 read size 0 before any records, so every one is admitted


def test_a_call_nobody_joins_expires_after_the_token_ttl_but_a_joined_one_lasts_to_max_seconds():
    lim = InMemoryCallLimiter(10, 60.0, 100, 1800.0, 100, 100, token_ttl=600.0)
    lim.admit("a", 0.0, "unjoined")
    lim.admit("a", 1.0, "joined")
    lim.mark_joined("joined")
    assert lim.take_lapsed(599.0) == []
    assert lim.take_lapsed(600.0) == ["unjoined"]
    assert lim.take_lapsed(601.0) == []  # handed over once
    assert "joined" in lim._live
    assert lim.take_lapsed(1801.0) == ["joined"] and "joined" not in lim._live  # a joined call past max seconds is freed and reported too


def test_a_younger_unjoined_call_expires_before_an_older_joined_one():
    lim = InMemoryCallLimiter(10, 60.0, 2, 1800.0, 100, 100, token_ttl=600.0)
    lim.admit("a", 0.0, "old")
    lim.mark_joined("old")
    lim.admit("b", 100.0, "young")
    assert lim.admit("c", 701.0, "new") is None  # the young one lapsed at 700, so a line is free
    assert lim.take_lapsed(701.0) == ["young"]


def test_the_token_ttl_never_outlasts_max_seconds():
    lim = InMemoryCallLimiter(10, 60.0, 100, 100.0, 100, 100, token_ttl=600.0)
    lim.admit("a", 0.0, "c")
    assert lim.take_lapsed(100.0) == ["c"]
