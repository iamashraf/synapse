import asyncio
import inspect
from collections import Counter

import pytest

pytest.importorskip("langgraph")
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START
from langgraph.types import Command

from flow_fixtures import mutate
from synapse.flow import machine
from synapse.workers.flow_graph import compile_flow, build, graph_target, route, structure_digest

CFG = {"configurable": {"thread_id": "t"}}


class Recorder:
    """An effects fn that counts calls per step and returns the next scripted event for non-waiting steps."""

    def __init__(self, returns=None):
        self.calls: list[str] = []
        self.returns = returns or {}

    async def __call__(self, step_id, state):
        self.calls.append(step_id)
        return self.returns.get(step_id)


def run(coro):
    return asyncio.run(coro)


def doc_with_say_and_action():
    def f(d):
        d["start"] = "hello"
        d["steps"]["hello"] = {"type": "say", "line": "GREETING", "timeout_s": 5, "on": {"ok": "pick", "timeout": "bye"}}
        d["steps"]["pick"] = {"type": "say", "line": "GREETING", "required": True, "timeout_s": 5,
                              "on": {"ok": "act", "timeout": "bye"}}
        d["steps"]["act"] = {"type": "action", "action": "list_cards", "timeout_s": 5,
                             "on": {"ok": "front", "refused": "bye", "error": "bye"}}
    return mutate(f)


def test_waiting_step_has_enter_and_wait_nodes():
    g = compile_flow(mutate(), Recorder())
    for sid in ("front", "lost_card", "freeze_confirm"):
        assert {f"{sid}__enter", f"{sid}__wait"} <= set(g.nodes)
        assert (f"{sid}__enter", f"{sid}__wait") in g.edges
    assert "pick__wait" in compile_flow(doc_with_say_and_action(), Recorder()).nodes  # say(required)


def test_non_waiting_step_has_only_enter_node():
    g = compile_flow(doc_with_say_and_action(), Recorder())
    for sid in ("hello", "act", "bye"):
        assert f"{sid}__enter" in g.nodes and f"{sid}__wait" not in g.nodes


def test_wait_node_only_interrupts():
    doc = mutate()
    rec = Recorder()

    async def go():
        graph = build(doc, rec)
        await graph.ainvoke({"step": "front", "event": None, "seq": 0}, CFG)
        assert rec.calls == ["front"]  # the wait node ran and called nothing
        out = await graph.ainvoke(Command(resume="handoff_lost_card"), CFG)
        assert rec.calls == ["front", "lost_card"] and "__interrupt__" in out
    run(go())


def test_one_conditional_edge_per_on_entry():
    doc = mutate()
    g = compile_flow(doc, Recorder())
    for sid, step in doc.steps.items():
        if not step.on:
            continue
        source = f"{sid}__wait" if f"{sid}__wait" in g.nodes else f"{sid}__enter"
        assert list(g.branches[source]) == ["route"] or len(g.branches[source]) == 1
        (branch,) = g.branches[source].values()
        assert branch.ends == {e: f"{t}__enter" for e, t in step.on.items()}


def test_terminal_steps_go_to_end():
    doc = mutate(lambda d: d["steps"].update(esc={"type": "escalate", "queue": "lost_card"}))
    g = compile_flow(doc, Recorder())
    for sid in ("bye", "esc"):
        assert (f"{sid}__enter", END) in g.edges and f"{sid}__enter" not in g.branches
    assert (START, "front__enter") in g.edges


def test_edges_computed_from_document_not_from_callstate():
    doc = mutate()
    rec = Recorder({"front": "timeout"})  # a waiting step's return is ignored

    async def go():
        graph = build(doc, rec)
        out = await graph.ainvoke({"step": "front", "event": None, "seq": 0}, CFG)
        assert "__interrupt__" in out and rec.calls == ["front"]
        await graph.ainvoke(Command(resume="handoff_lost_card"), CFG)
        assert rec.calls == ["front", "lost_card"]
    run(go())
    assert graph_target(doc, "front", "handoff_lost_card") == "lost_card"


def test_non_waiting_enter_event_picks_the_edge():
    doc = doc_with_say_and_action()

    async def go():
        rec = Recorder({"hello": "timeout"})
        out = await build(doc, rec).ainvoke({"step": "hello", "event": None, "seq": 0}, CFG)
        assert rec.calls == ["hello", "bye"] and out["step"] == "bye" and out["seq"] == 2
    run(go())


def test_compile_is_pure_of_caller_text():
    on = {"ok": "bye"}
    router = route("front", on)
    assert list(inspect.signature(router).parameters) == ["state"]
    from synapse.workers.flow_graph import FlowState
    assert set(FlowState.__annotations__) == {"step", "event", "seq"}
    assert router({"step": "front", "event": "ok", "seq": 0}) == "ok"
    with pytest.raises(machine.Refused) as e:
        router({"step": "front", "event": "bogus", "seq": 0})
    assert e.value.reason == "event_not_in_step"
    assert graph_target(mutate(), "front", "bogus") is None


def test_graph_has_no_checkpointer_other_than_in_memory():
    graph = build(mutate(), Recorder())
    assert type(graph.checkpointer) is InMemorySaver


def test_resume_runs_enter_effect_once():
    doc = mutate(lambda d: d["steps"]["front"]["on"].update(timeout="bye"))
    rec = Recorder()

    async def go():
        graph = build(doc, rec)
        await graph.ainvoke({"step": "front", "event": None, "seq": 0}, CFG)
        for _ in range(3):
            await graph.ainvoke(Command(resume="timeout"), CFG)
    run(go())
    assert Counter(rec.calls) == {"front": 1, "bye": 1}


def test_event_repeat_is_noop_through_the_graph():
    rec = Recorder()

    async def go():
        graph = build(mutate(), rec)
        await graph.ainvoke({"step": "front", "event": None, "seq": 0}, CFG)
        await graph.ainvoke(Command(resume="handoff_lost_card"), CFG)
        await graph.ainvoke(Command(resume="timeout"), CFG)  # lost_card -> bye
        for _ in range(2):
            await graph.ainvoke(Command(resume="timeout"), CFG)
    run(go())
    assert Counter(rec.calls) == {"front": 1, "lost_card": 1, "bye": 1}


def _shape(g):
    return sorted(g.nodes), sorted(g.edges), {s: [b.ends for b in bs.values()] for s, bs in g.branches.items()}


def test_stub_effects_compile_the_same_shape():
    doc = mutate()
    assert _shape(compile_flow(doc)) == _shape(compile_flow(doc, Recorder()))


def test_structure_digest_is_stable_and_tracks_the_graph(monkeypatch):
    import importlib.metadata as md
    doc = mutate()
    assert structure_digest(doc) == structure_digest(mutate()) and len(structure_digest(doc)) == 64
    assert structure_digest(doc) != structure_digest(mutate(lambda d: d["steps"]["front"]["on"].update(timeout="lost_card")))
    before, real = structure_digest(doc), md.version
    monkeypatch.setattr(md, "version", lambda n: "0.0.0" if n == "langgraph" else real(n))
    assert structure_digest(doc) != before
