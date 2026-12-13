"""The call-state graph host: one compiled graph per (flow, sha256) shared by every call, the per-call effect passed at
run time, moves as Command(resume=event) on the call's thread with one record per node, resync through Overwrite, and
the engine choice that never runs a graph-only document without its state. No service, no model, no saver but memory."""
import gc
import os
import subprocess
import sys
import threading
import weakref
from pathlib import Path
from types import SimpleNamespace

import psycopg
import pytest

pytest.importorskip("langgraph")

from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt
from typing_extensions import TypedDict

from synapse.callstate import graphhost as gh
from synapse.flow import loader
from synapse.flow.machine import Refused
from synapse.workers import flow_graph
from synapse.workers.flow_graph import initial_state
from test_flowdoc_v2 import doc, target_doc, with_call

ROOT = Path(__file__).resolve().parents[1]
FLOW_FILES = sorted(ROOT.glob("flows/*/v*.yaml"))


def keyed(d):
    return d, loader.sha256(d)


def ctx(call_id, seen=None, events=None, d=None):
    d = d or doc()
    def effect(step_id, state):
        if seen is not None:
            seen.append((call_id, step_id))
        return (events or {}).get(step_id)
    return gh.RunCtx(call_id=call_id, effect=effect, doc=d)


# ---- engine choice


def test_there_are_23_flow_files_and_each_runs_on_the_machine_or_the_graph():
    assert len(FLOW_FILES) == 23
    for path in FLOW_FILES:
        d, _ = loader.load_file(path)
        assert not gh.needs_graph(d), path
        assert gh.engine_for(d, None) == "machine" and gh.engine_for(d, "") == "machine"
        assert gh.engine_for(d, "graph") == "graph"


@pytest.mark.parametrize("d", [doc(), doc(with_call()), target_doc(state={"x": {"type": "bool", "default": False}})])
def test_a_graph_only_document_is_refused_while_the_graph_engine_is_off(d):
    assert gh.needs_graph(d)
    for setting in (None, "", "machine", "Graph"):
        with pytest.raises(gh.HostRefused) as e:
            gh.engine_for(d, setting)
        assert e.value.reason == "graph_engine_off" and "FLOW_EXEC" in str(e.value)
    assert gh.engine_for(d, "graph") == "graph"


def test_callstate_and_the_host_module_import_no_langgraph_while_the_flag_is_off():
    code = ("import os, sys; os.environ.pop('FLOW_EXEC', None); import synapse.callstate.app; "
            "from synapse.callstate import graphhost as gh; from test_flowdoc_v2 import doc; "
            "assert gh.engine_for(doc(lambda d: None), 'graph') == 'graph'; gh.GraphCache(); "
            "bad = [m for m in sys.modules if m.split('.')[0] in ('langgraph', 'langchain_core') "
            "or m == 'synapse.workers.flow_graph']; print(bad); sys.exit(1 if bad else 0)")
    env = {k: v for k, v in os.environ.items() if k != "FLOW_EXEC"} | {"PYTHONPATH": f"{ROOT}:{ROOT / 'tests'}"}
    r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=120, cwd=ROOT, env=env)
    assert r.returncode == 0, r.stdout + r.stderr[-800:]


# ---- the cache


def counting_compiles(monkeypatch):
    calls = []
    real = flow_graph.compile_flow

    def compile_flow(d, effects=None, **kw):
        calls.append(d.flow)
        return real(d, effects, **kw)
    monkeypatch.setattr(flow_graph, "compile_flow", compile_flow)
    return calls


def test_one_compile_per_key_across_many_threads(monkeypatch):
    calls = counting_compiles(monkeypatch)
    cache, (d, sha) = gh.GraphCache(), keyed(doc())
    barrier, got = threading.Barrier(16), []

    def get():
        barrier.wait()
        got.append(cache.get(d, sha))
    threads = [threading.Thread(target=get) for _ in range(16)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert calls == ["card_kind_line"] and len(got) == 16 and all(g is got[0] for g in got)
    other = keyed(doc(lambda x: x["state"]["tries"].update(default=3)))
    assert cache.get(*other) is not got[0] and len(calls) == 2


def test_the_cache_is_bounded_and_evicts_the_least_recently_used(monkeypatch):
    calls = counting_compiles(monkeypatch)
    cache = gh.GraphCache(max_size=2)
    a, b, c = (keyed(doc(lambda x, n=n: x["state"]["tries"].update(default=n))) for n in (1, 2, 3))
    ga = cache.get(*a)
    cache.get(*b)
    assert cache.get(*a) is ga  # a is now the most recent
    cache.get(*c)  # evicts b
    assert len(cache) == 2 and cache.get(*a) is ga and len(calls) == 3
    cache.get(*b)
    assert len(calls) == 4


def test_a_document_that_is_not_its_key_is_refused_and_not_cached():
    cache, d = gh.GraphCache(), doc()
    with pytest.raises(gh.HostRefused) as e:
        cache.get(d, "0" * 64)
    assert e.value.reason == "doc_mismatch" and len(cache) == 0


def test_served_flows_lists_the_flows_files_and_the_studio_lines_and_warm_all_compiles_them(monkeypatch):
    calls = counting_compiles(monkeypatch)
    (da, sa), (db, sb) = (keyed(doc(lambda x, n=n: x["state"]["tries"].update(default=n))) for n in (1, 2))
    flows = SimpleNamespace(snapshot=SimpleNamespace(active={"f": ("v001", sa, da)}))
    studio = SimpleNamespace(docs=lambda: [(db, sb)])
    served = gh.served_flows(flows, studio)
    assert served == [(da, sa), (db, sb)]
    assert gh.served_flows(SimpleNamespace(snapshot=None), object()) == []  # no snapshot, no studio: nothing
    cache = gh.GraphCache()
    assert cache.warm_all(served) == [] and len(calls) == 2 and len(cache) == 2


def test_the_cache_logs_each_compile_and_eviction_and_counts_hits_misses_evictions(monkeypatch, caplog):
    counting_compiles(monkeypatch)
    cache = gh.GraphCache(max_size=1)
    a, b = (keyed(doc(lambda x, n=n: x["state"]["tries"].update(default=n))) for n in (1, 2))
    with caplog.at_level("INFO", logger="synapse.callstate"):
        cache.get(*a)
        cache.get(*a)
        cache.get(*b)  # evicts a
    assert cache.stats == {"hits": 1, "misses": 2, "evictions": 1}
    text = "\n".join(r.getMessage() for r in caplog.records)
    assert text.count("compiled") == 2 and a[1][:12] in text and b[1][:12] in text and " ms" in text
    assert "evicted" in text and "card_kind_line" in text


def test_a_hit_refuses_a_document_that_is_not_its_key_and_accepts_an_equal_copy():
    cache = gh.GraphCache()
    a, b = (keyed(doc(lambda x, n=n: x["state"]["tries"].update(default=n))) for n in (1, 2))
    graph = cache.get(*b)
    with pytest.raises(gh.HostRefused) as e:
        cache.get(a[0], b[1])  # a's document under b's key: a hit that would run b's graph
    assert e.value.reason == "doc_mismatch"
    copy = doc(lambda x: x["state"]["tries"].update(default=2))
    assert cache.get(copy, b[1]) is graph and len(cache) == 1


def test_a_compile_failure_is_refused_with_the_plain_error_for_every_waiter(monkeypatch):
    started, release = threading.Event(), threading.Event()

    def broken(d, effects=None, **kw):
        started.set()
        release.wait(5)
        raise ValueError("node name clash")
    monkeypatch.setattr(flow_graph, "compile_flow", broken)
    cache, (d, sha), errors = gh.GraphCache(), keyed(doc()), []

    def get():
        try:
            cache.get(d, sha)
        except gh.HostRefused as e:
            errors.append(e)
    threads = [threading.Thread(target=get) for _ in range(4)]
    threads[0].start()
    started.wait(5)
    for t in threads[1:]:
        t.start()
    release.set()
    for t in threads:
        t.join()
    assert len(errors) == 4 and {e.reason for e in errors} == {"compile_failed"}
    assert all("node name clash" in str(e) and "card_kind_line" in str(e) for e in errors)
    assert len(cache) == 0 and cache.warm_all([(d, sha)])[0].reason == "compile_failed"


def test_compile_never_runs_a_node(monkeypatch):
    monkeypatch.setattr(gh, "_effect", lambda step_id, state: (_ for _ in ()).throw(AssertionError("a node ran")))
    assert gh.GraphCache().get(*keyed(doc(with_call()))) is not None


def test_warm_all_compiles_every_published_document_and_reports_the_bad_ones(monkeypatch):
    calls = counting_compiles(monkeypatch)
    docs = [keyed(loader.load_file(p)[0]) for p in FLOW_FILES] + [(doc(), "f" * 64)]
    cache = gh.GraphCache(max_size=64)
    failed = cache.warm_all(docs)
    assert [f.reason for f in failed] == ["doc_mismatch"] and len(cache) == 23 and len(calls) == 23
    assert cache.warm_all(docs[:23]) == [] and len(calls) == 23


# ---- moves


def test_a_call_moves_on_its_thread_with_one_record_per_node():
    d = doc()
    graph, binder = gh.GraphCache().get(*keyed(d)), gh.MemoryBinder()
    first = gh.start(graph, binder, "call-1", initial_state(d), ctx("call-1", d=d))
    assert first.waiting and first.next == ("front__wait",)
    assert [(r.node, r.step, r.status) for r in first.records] == [("front__enter", "front", "done"),
                                                                     ("front__wait", "front", "waiting")]
    enter = first.records[0]
    assert enter.call_id == "call-1" and enter.delta == {"step": "front", "event": None, "seq": 1}
    assert enter.agent == "front_door" and enter.tool is None and enter.cost is None and enter.ns == ""
    assert enter.started <= enter.ended and enter.duration_ms >= 0 and enter.lg_step >= 0
    move = gh.dispatch(graph, binder, "call-1", "handoff_lost_card", ctx("call-1", d=d))
    assert move.next == ("lost_card__wait",) and move.values["v__tries"] == 1 and move.values["v__note"] == "front_done"
    assert [(r.node, r.status) for r in move.records] == [("front__wait", "done"), ("lost_card__enter", "done"),
                                                          ("lost_card__wait", "waiting")]
    assert move.records[0].delta == {"event": "handoff_lost_card", "v__tries": 1, "v__note": "front_done"}
    assert graph.checkpointer is None  # the saver is bound per move, never into the shared graph


def test_the_thread_rules_are_plain_refusals():
    d = doc()
    graph, binder = gh.GraphCache().get(*keyed(d)), gh.MemoryBinder()
    with pytest.raises(gh.HostRefused) as e:
        gh.dispatch(graph, binder, "nobody", "timeout", ctx("nobody"))
    assert e.value.reason == "no_thread"
    gh.start(graph, binder, "c", initial_state(d), ctx("c"))
    with pytest.raises(gh.HostRefused) as e:
        gh.start(graph, binder, "c", initial_state(d), ctx("c"))
    assert e.value.reason == "thread_exists"
    end = gh.dispatch(graph, binder, "c", "timeout", ctx("c"))  # front -> bye, an end step
    assert not end.waiting and end.values["step"] == "bye"
    with pytest.raises(gh.HostRefused) as e:
        gh.dispatch(graph, binder, "c", "timeout", ctx("c"))
    assert e.value.reason == "thread_finished"


def test_a_refused_event_changes_nothing_and_a_good_one_still_moves():
    d = doc()
    graph, binder = gh.GraphCache().get(*keyed(d)), gh.MemoryBinder()
    gh.start(graph, binder, "c", initial_state(d), ctx("c"))
    with pytest.raises(gh.HostRefused) as e:
        gh.dispatch(graph, binder, "c", "no_such_event", ctx("c"))
    assert e.value.reason == "event_refused"
    snap = binder.bind(graph).get_state({"configurable": {"thread_id": "c"}})
    assert snap.next == ("front__wait",) and not any(t.error for t in snap.tasks)
    assert gh.dispatch(graph, binder, "c", "handoff_lost_card", ctx("c")).values["step"] == "lost_card"


def test_why_the_event_is_checked_before_the_run():
    """The graph's own router refusal is not enough: it leaves the bad resume value behind, and the next good event
    silently resumes with it. This pins the LangGraph behaviour the pre-check exists for."""
    from langgraph.types import Command
    d = doc()
    graph, binder = gh.GraphCache().get(*keyed(d)), gh.MemoryBinder()
    gh.start(graph, binder, "c", initial_state(d), ctx("c"))
    bound, cfg = binder.bind(graph), {"configurable": {"thread_id": "c"}}
    with pytest.raises(Refused):
        bound.invoke(Command(resume="no_such_event"), cfg, context=ctx("c"))
    assert bound.invoke(Command(resume="handoff_lost_card"), cfg, context=ctx("c"))["event"] == "no_such_event"


def test_an_effect_that_raises_leaves_the_move_with_no_records():
    d = doc()
    graph, binder = gh.GraphCache().get(*keyed(d)), gh.MemoryBinder()
    gh.start(graph, binder, "c", initial_state(d), ctx("c"))

    def boom(step_id, state):
        raise RuntimeError("bank down")
    with pytest.raises(RuntimeError, match="bank down"):
        gh.dispatch(graph, binder, "c", "handoff_lost_card", gh.RunCtx("c", boom, d))
    with pytest.raises(gh.HostRefused) as e:  # not rolled back (memory saver): a resume would re-run the effect
        gh.dispatch(graph, binder, "c", "timeout", ctx("c"))
    assert e.value.reason == "thread_broken"


def test_two_interleaved_calls_on_one_graph_each_get_their_own_effect():
    d = doc()
    graph, binder, seen = gh.GraphCache().get(*keyed(d)), gh.MemoryBinder(), []
    turn = [threading.Semaphore(1), threading.Semaphore(0)]
    script = ["handoff_lost_card", "confirm_request_freeze", "yes", "handoff_front_door"]

    def call(i):
        cid = f"call-{i}"
        for n in range(len(script) + 1):
            turn[i].acquire()
            if n == 0:
                gh.start(graph, binder, cid, initial_state(d), ctx(cid, seen))
            else:
                gh.dispatch(graph, binder, cid, script[n - 1], ctx(cid, seen))
            turn[1 - i].release()
    threads = [threading.Thread(target=call, args=(i,)) for i in (0, 1)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    mine = {cid: [s for c, s in seen if c == cid] for cid in ("call-0", "call-1")}
    assert mine["call-0"] == mine["call-1"] == ["front", "lost_card", "freeze_confirm", "lost_card", "front"]
    assert [c for c, _ in seen[:4]] == ["call-0", "call-1", "call-0", "call-1"]  # they did interleave


def test_the_per_call_effect_is_not_kept_after_the_move():
    d = doc()
    graph, binder = gh.GraphCache().get(*keyed(d)), gh.MemoryBinder()

    class Effect:
        def __call__(self, step_id, state):
            return None
    effect = Effect()
    ref = weakref.ref(effect)
    gh.start(graph, binder, "c", initial_state(d), gh.RunCtx("c", effect, d))
    del effect
    gc.collect()
    assert ref() is None


class Child(TypedDict):
    step: str


def test_namespaced_checkpoints_of_a_subgraph_resume_through_the_binder():
    def ask(name):
        def node(state):
            return {"step": interrupt({"step": name})}
        return node
    child = StateGraph(Child)
    child.add_node("one__wait", ask("one"))
    child.add_node("two__wait", ask("two"))
    child.add_edge(START, "one__wait")
    child.add_edge("one__wait", "two__wait")
    child.add_edge("two__wait", END)
    parent = StateGraph(Child)
    parent.add_node("inner", child.compile())
    parent.add_edge(START, "inner")
    parent.add_edge("inner", END)
    graph, binder = parent.compile(), gh.MemoryBinder()
    first = gh.start(graph, binder, "c", {"step": ""}, ctx("c"))
    assert first.next == ("inner",)
    inner = [r for r in first.records if r.node == "one__wait"]
    assert inner and inner[0].ns.startswith("inner:") and inner[0].status == "waiting"
    second = gh.dispatch(graph, binder, "c", "a", ctx("c"))
    waiting = [(r.node, r.ns.split(":")[0]) for r in second.records if r.status == "waiting"]
    assert second.next == ("inner",) and waiting == [("two__wait", "inner"), ("inner", "")]  # the parent waits too
    third = gh.dispatch(graph, binder, "c", "b", ctx("c"))
    assert not third.waiting and third.values == {"step": "b"}


# ---- resync


def test_resync_overwrites_reducer_keys_and_keeps_the_position():
    d = doc()
    graph, binder = gh.GraphCache().get(*keyed(d)), gh.MemoryBinder()
    gh.start(graph, binder, "c", initial_state(d), ctx("c"))
    gh.dispatch(graph, binder, "c", "handoff_lost_card", ctx("c"))  # tries 1
    cfg = {"configurable": {"thread_id": "c"}}
    before = binder.bind(graph).get_state(cfg)
    assert before.values["v__tries"] == 1 and before.next == ("lost_card__wait",)
    gh.resync(graph, binder, "c", {"v__tries": 5, "v__asked_twice": True, "v__note": "again"})
    after = binder.bind(graph).get_state(cfg)
    assert after.values["v__tries"] == 5 and after.values["v__asked_twice"] is True and after.values["v__note"] == "again"
    assert after.next == before.next
    gh.resync(graph, binder, "c", {"v__asked_twice": True})
    assert binder.bind(graph).get_state(cfg).values["v__asked_twice"] is True  # a latch stays latched
    plain = binder.bind(graph)
    plain.update_state(cfg, {"v__tries": 5})
    assert plain.get_state(cfg).values["v__tries"] == 10  # without Overwrite the reducer adds again


def test_resync_onto_an_empty_thread_rebuilds_the_position():
    d = doc()
    graph, binder = gh.GraphCache().get(*keyed(d)), gh.MemoryBinder()
    values = {**initial_state(d), "step": "lost_card", "seq": 2, "v__tries": 1}
    gh.resync(graph, binder, "c", values, as_node="lost_card__enter")
    snap = binder.bind(graph).get_state({"configurable": {"thread_id": "c"}})
    assert snap.next == ("lost_card__wait",) and snap.values["v__tries"] == 1 and snap.values["step"] == "lost_card"
    assert gh.dispatch(graph, binder, "c", "timeout", ctx("c")).values["step"] == "bye"


@pytest.mark.parametrize("err, passes", [(psycopg.DataError("NUL"), False), (psycopg.IntegrityError("dup"), False),
                                         (psycopg.OperationalError("gone"), True)])
def test_a_statement_error_in_a_graph_run_goes_to_a_person_a_connection_error_stays_a_503(err, passes):
    import contextlib
    from synapse.callstate import graphexec

    binder = SimpleNamespace(deadline=contextlib.nullcontext)

    def run():
        raise err
    with pytest.raises(psycopg.OperationalError if passes else graphexec.GraphFault):
        graphexec._run(SimpleNamespace(binder=binder, call_id="c"), run)
