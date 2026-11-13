import threading

from synapse.callstate.limits import InMemoryCallLimiter, Refusal


def limiter(rate=3, window=60.0, cap=100, max_seconds=1800.0, max_clients=10000):
    return InMemoryCallLimiter(rate, window, cap, max_seconds, max_clients)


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


def test_client_table_is_bounded_and_fails_closed():
    lim = limiter(max_clients=2)
    assert lim.admit("a", 0.0, "c0") is None
    assert lim.admit("b", 1.0, "c1") is None
    assert lim.admit("c", 2.0, "c2").reason == "rate_limit"  # new client refused when full
    assert lim.admit("a", 3.0, "c3") is None  # a known client still works
    assert lim.admit("c", 61.0, "c2") is None  # a's and b's windows are empty, so there is room
    assert len(lim._clients) <= 2


def test_idle_client_state_is_dropped():
    lim = limiter()
    for i in range(50):
        lim.admit(f"k{i}", 0.0, f"c{i}")
    lim.admit("late", 60.0, "z")
    assert list(lim._clients) == ["late"]


def test_admit_is_thread_safe():
    lim = limiter(rate=10, cap=1000)
    results = []

    def go(i):
        results.append(lim.admit("a", 0.0, f"c{i}"))

    threads = [threading.Thread(target=go, args=(i,)) for i in range(200)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert results.count(None) == 10
