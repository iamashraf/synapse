"""The sync engine under contention: a snapshot never loses to an older one, a stale pass never overwrites a newer commit, and nothing a
provider does (a hang included) holds the document lock, the list or the approve for longer than its budget."""
import threading
import time

import pytest
from ingest_fakes import IngestFake, Reply
from ingest_harness import Harness

from synapse.knowledge.sync.outbox import PENDING
from test_knowledge_documents_sync import Service


@pytest.fixture
def fake():
    f = IngestFake()
    yield f
    f.close()


@pytest.fixture
def h(tmp_path, fake):
    x = Harness(tmp_path, fake)
    yield x
    x.close()


def free(lock, within=0.3) -> bool:
    """Whether another thread can take the lock: an RLock is always free to its own holder."""
    got = []
    def grab():
        got.append(lock.acquire(timeout=within))
        if got[0]:
            lock.release()
    t = threading.Thread(target=grab)
    t.start()
    t.join()
    return got[0]


def test_an_older_snapshot_never_overwrites_the_withdrawn_set_of_a_newer_one(h):
    h.approve("wire-fees")
    real, first = h.store.lock, threading.Event()
    done = threading.Event()

    class Gate:
        """The snapshot's lock: once the first snapshot has released it, hold that thread until the withdraw and its own snapshot are done."""
        def __enter__(self):
            real.acquire()
        def __exit__(self, *a):
            real.release()
            if not first.is_set():
                first.set()
                done.wait(1.0)   # the old code assigned its older set only after this point
    h.store.lock = Gate()
    old = threading.Thread(target=h.engine.snapshot)
    old.start()
    first.wait(1.0)
    h.store.lock = real
    h.withdraw("wire-fees")
    h.engine.snapshot()
    done.set()
    old.join()
    assert h.engine.withdrawn_ids() == {"wire-fees"}


def test_a_pass_from_a_snapshot_older_than_a_withdraw_neither_sends_the_put_nor_overwrites_the_delete_row(h, fake):
    h.approve("wire-fees")
    epoch, old = h.engine._read()   # the tick's snapshot: the document is a put
    h.withdraw("wire-fees")
    with h.store.lock:
        h.engine.note(["wire-fees"])   # the withdraw's commit notes a delete
    p = h.providers["p0"]
    h.engine._passes(p, old, epoch, lambda: {})   # the tick goes on with what it read
    assert fake.calls("PUT") == []
    row = h.row("wire-fees")
    assert (row.op, row.state) == ("delete", PENDING)
    h.engine.attempt(["wire-fees"])   # the withdraw's own attempt then sends the delete
    assert h.row("wire-fees").op == "delete" and "wire-fees" in fake.tombstones and "wire-fees" not in fake.docs


def test_a_result_that_arrives_after_the_withdraw_does_not_turn_the_delete_row_into_put_synced(h, fake):
    h.approve("wire-fees")
    stale = h.engine.snapshot()["wire-fees"]
    h.withdraw("wire-fees")
    with h.store.lock:
        h.engine.note(["wire-fees"])
    h.outbox.synced("wire-fees", "p0", "put", stale.fingerprint, "v9")   # the slow put of the old want finishes
    assert (h.row("wire-fees").op, h.row("wire-fees").state) == ("delete", PENDING)


def test_a_provider_that_hangs_is_waited_on_for_the_budget_only_and_the_lock_and_list_stay_free(tmp_path, fake, clock_bound):
    x = Harness(tmp_path, fake)
    try:
        x.engine.inline_budget_s = 0.3
        fake.fault("PUT", "/v1/documents", Reply(200, {}, delay=2.5), times=9)   # past the client's 1 s timeout
        x.approve("wire-fees")
        started = time.monotonic()
        with x.store.lock:
            x.engine.note(["wire-fees"])
        lock_elapsed = time.monotonic() - started
        x.engine.attempt(["wire-fees"])
        total_elapsed = time.monotonic() - started
        assert not clock_bound or lock_elapsed < 0.2
        assert not clock_bound or total_elapsed < 1.0   # the lock was held for the note only; the approve answered at its budget
        assert free(x.store.lock)   # the worker is still inside the provider call: the lock is not
        listed = time.monotonic()
        state = x.engine.status()["wire-fees"].state
        assert state == "pending"
        assert not clock_bound or time.monotonic() - listed < 0.2
    finally:
        x.close()


def test_the_approve_route_answers_pending_within_its_budget_when_the_provider_hangs(tmp_path, fake, clock_bound):
    s = Service(tmp_path, fake)
    try:
        s.h.engine.inline_budget_s = 0.3
        s.upload()
        fake.fault("PUT", "/v1/documents/wire-fees", Reply(200, {}, delay=2.5), times=9)
        started = time.monotonic()
        r = s.approve()
        assert r.status_code == 200 and r.json()["sync"]["state"] == "pending"
        assert not clock_bound or time.monotonic() - started < 1.2
        started = time.monotonic()
        assert s.call("GET", "/documents").status_code == 200 and s.call("GET", "/documents/wire-fees").status_code == 200
        assert not clock_bound or time.monotonic() - started < 0.5   # list and detail never wait on the provider
    finally:
        s.h.close()


def test_a_withdraw_during_a_slow_put_waits_its_turn_at_the_provider_and_the_put_never_outlives_it(tmp_path, fake):
    x = Harness(tmp_path, fake)
    try:
        x.engine.inline_budget_s = 0.2
        fake.fault("PUT", "/v1/documents/wire-fees", Reply(200, {}, delay=0.6), times=1)   # the first put is slow but answers
        x.approve("wire-fees")
        x.commit(["wire-fees"])   # answers pending at the budget; a worker is still putting
        x.withdraw("wire-fees")
        x.commit(["wire-fees"])
        x.engine.inline_budget_s = 3.0
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and "wire-fees" not in fake.tombstones:
            x.now[0] += 400
            x.tick()
            time.sleep(0.1)
        assert "wire-fees" in fake.tombstones and "wire-fees" not in fake.docs
        assert [c[0] for c in fake.calls() if c[0] in ("PUT", "DELETE")][-1] == "DELETE"
    finally:
        x.close()
