"""Helpers for the race tests: release N workers at the same instant, collect every result and every error."""
import threading

JOIN = 120  # an upper bound for a hung worker, never a wait the tests rely on


def race(n, fn, *, timeout=JOIN):
    """Run fn(i) in n threads released together by a barrier. Returns (results, errors), each indexed by worker."""
    start = threading.Barrier(n)
    results, errors = [None] * n, [None] * n

    def work(i):
        try:
            start.wait(JOIN)
            results[i] = fn(i)
        except BaseException as e:  # noqa: BLE001 - the test inspects it
            errors[i] = e

    threads = [threading.Thread(target=work, args=(i,), daemon=True) for i in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout)
    assert not any(t.is_alive() for t in threads), "a worker hung"
    return results, errors


def race_ok(n, fn, **kw):
    """Like race, but any worker error fails the test."""
    results, errors = race(n, fn, **kw)
    assert not any(errors), [e for e in errors if e][:3]
    return results
