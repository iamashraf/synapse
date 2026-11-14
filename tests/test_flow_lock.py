"""flows/.lock: every writer is exclusive, call-state reads shared, the lock file is not part of the set hash."""
import multiprocessing
import threading
import time

from flow_fixtures import EXAMPLE
from flow_registry_fixtures import ACTOR, CHANNEL, EXAMPLE_V2, add, clock, publish, roots
from synapse.callstate.flowsnap import load, set_sha
from synapse.flow import lines, store
from synapse.flow.lock import flow_lock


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
