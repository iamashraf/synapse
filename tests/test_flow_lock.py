"""flows/.lock: every writer is exclusive, call-state reads shared, the lock file is not part of the set hash."""
import multiprocessing
import threading
import time

import pytest

from flow_fixtures import EXAMPLE
from flow_registry_fixtures import ACTOR, CHANNEL, EXAMPLE_V2, add, clock, publish, roots
from synapse.callstate.flowsnap import load, set_sha
from synapse.flow import lines, store
from synapse.flow.lock import LockTimeout, flow_lock


def _texts(n):
    return [EXAMPLE.replace("Front door, then the lost-card team.", f"Front door, then the lost-card team (n{i}).")
            for i in range(n)]


def _add(root, prompts, text):
    store.add_candidate("lost_card_line", text, fmt="yaml", actor=ACTOR, channel=CHANNEL, now=clock, root=root,
                        prompts_root=prompts)


def _bind(root, i):
    lines.bind(f"l{i}", "lost_card_line", "v001", number=None, label="x", exposure="public", actor=ACTOR,
               channel=CHANNEL, approval=None, now=clock, root=root)


def _proc_add(root, prompts, text):
    _add(root, prompts, text)


def _proc_bind(root, _prompts, i):
    _bind(root, i)


def _seed(tmp_path):
    root, prompts = roots(tmp_path)
    add(root, prompts)
    publish(root, prompts, "v001")
    return root, prompts


def _check(root, prompts, n_versions):
    store.verify_audit(root)  # raises on a broken chain
    assert sorted(store.load_registry(root, prompts_root=prompts).flows["lost_card_line"].versions) == \
        [f"v{i:03d}" for i in range(1, n_versions + 1)]


def test_threads_publishing_and_binding_keep_a_verifiable_chain_and_unique_versions(tmp_path):
    root, prompts = _seed(tmp_path)
    jobs = [threading.Thread(target=_add, args=(root, prompts, t)) for t in _texts(6)]
    jobs += [threading.Thread(target=_bind, args=(root, i)) for i in range(6)]
    [j.start() for j in jobs]
    [j.join() for j in jobs]
    _check(root, prompts, 7)
    assert len(lines.list_lines(root)) == 6


def test_processes_publishing_and_binding_keep_a_verifiable_chain_and_unique_versions(tmp_path):
    root, prompts = _seed(tmp_path)
    ctx = multiprocessing.get_context("spawn")
    jobs = [ctx.Process(target=_proc_add, args=(root, prompts, t)) for t in _texts(4)]
    jobs += [ctx.Process(target=_proc_bind, args=(root, prompts, i)) for i in range(4)]
    [j.start() for j in jobs]
    [j.join(60) for j in jobs]
    assert all(j.exitcode == 0 for j in jobs)
    _check(root, prompts, 5)
    assert len(lines.list_lines(root)) == 4


def test_a_reload_waits_for_the_writer_and_sees_a_consistent_pair(tmp_path):
    root, prompts = _seed(tmp_path)
    _add(root, prompts, EXAMPLE_V2)
    publish(root, prompts, "v002")
    done = {}
    with flow_lock(root):
        t = threading.Thread(target=lambda: done.update(snap=load(root, prompts)))
        t.start()
        time.sleep(0.4)
        assert t.is_alive()  # blocked behind the exclusive lock
        lines.bind("late", "lost_card_line", "v002", number=None, label="x", exposure="public", actor=ACTOR,
                   channel=CHANNEL, approval=None, now=clock, root=root)  # re-entrant: the holder may write
    t.join(10)
    assert not t.is_alive() and done["snap"] is not None
    assert done["snap"].lines["late"][1].version == "v002"


def test_the_lock_is_reentrant_per_thread(tmp_path):
    with flow_lock(tmp_path):
        with flow_lock(tmp_path):
            pass
        with flow_lock(tmp_path):
            pass


def test_the_lock_file_is_0600_and_not_part_of_the_set_hash(tmp_path):
    root, prompts = _seed(tmp_path)
    before = set_sha(root)
    with flow_lock(root):
        pass
    assert (root / ".lock").exists() and (root / ".lock").stat().st_mode & 0o777 == 0o600
    (root / ".lock").write_bytes(b"noise")
    assert set_sha(root) == before


# ---- deterministic cross-process handshakes: no sleep decides a result -------------------------------------------

def _holder(root, shared, held, release):
    with flow_lock(root, shared=shared):
        held.send("held")
        release.recv()


def _writer(root, trying, done):
    trying.send("trying")
    _bind(root, 99)
    done.send("done")


def _reader(root, shared, trying, done):
    trying.send("trying")
    with flow_lock(root, shared=shared):
        done.send("done")


def _start(target, *args):
    p = multiprocessing.get_context("spawn").Process(target=target, args=args)
    p.start()
    return p


def _hold(root, shared):
    ctx = multiprocessing.get_context("spawn")
    (held_r, held_w), (rel_r, rel_w) = ctx.Pipe(False), ctx.Pipe(False)
    a = _start(_holder, root, shared, held_w, rel_r)
    assert held_r.poll(30) and held_r.recv() == "held"
    return a, rel_w


def _contender(root, target, *extra):
    ctx = multiprocessing.get_context("spawn")
    (try_r, try_w), (done_r, done_w) = ctx.Pipe(False), ctx.Pipe(False)
    b = _start(target, root, *extra, try_w, done_w)
    assert try_r.poll(30)  # B is running and about to take the lock
    return b, done_r


def _finish(*procs):
    for p in procs:
        p.join(30)
        alive = p.is_alive()
        if alive:
            p.terminate()
        assert not alive and p.exitcode == 0


def test_a_writer_process_waits_for_the_exclusive_holder(tmp_path):
    root, _ = _seed(tmp_path)
    a, release = _hold(root, shared=False)
    b, done = _contender(root, _writer)
    try:
        assert not done.poll(1.0)  # still blocked while A holds
        release.send("go")
        assert done.poll(30) and done.recv() == "done"  # and it finishes after the release
    finally:
        _finish(a, b)
    assert "l99" in {x["id"] for x in lines.list_lines(root)}


def test_a_shared_reader_process_waits_for_the_exclusive_holder(tmp_path):
    root, _ = _seed(tmp_path)
    a, release = _hold(root, shared=False)
    b, done = _contender(root, _reader, True)
    try:
        assert not done.poll(1.0)
        release.send("go")
        assert done.poll(30) and done.recv() == "done"
    finally:
        _finish(a, b)


def test_two_shared_readers_do_not_block_each_other(tmp_path):
    root, _ = _seed(tmp_path)
    a, release = _hold(root, shared=True)
    b, done = _contender(root, _reader, True)
    try:
        assert done.poll(30) and done.recv() == "done"  # while A still holds shared
        release.send("go")
    finally:
        _finish(a, b)


def test_an_exclusive_writer_waits_for_a_shared_holder(tmp_path):
    root, _ = _seed(tmp_path)
    a, release = _hold(root, shared=True)
    b, done = _contender(root, _writer)
    try:
        assert not done.poll(1.0)
        release.send("go")
        assert done.poll(30)
    finally:
        _finish(a, b)


def test_a_lock_held_too_long_raises_lock_timeout(tmp_path):
    root, _ = _seed(tmp_path)
    a, release = _hold(root, shared=False)
    try:
        with pytest.raises(LockTimeout):
            with flow_lock(root, timeout=0.3):
                pass
        release.send("go")
    finally:
        _finish(a)


def test_taking_an_exclusive_lock_while_holding_a_shared_one_is_refused_not_deadlocked(tmp_path):
    with flow_lock(tmp_path, shared=True):
        with pytest.raises(RuntimeError, match="shared to exclusive"):
            with flow_lock(tmp_path):
                pass
