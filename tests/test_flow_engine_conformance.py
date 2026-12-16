"""The LangGraph compiler agrees with the position machine (graph part)."""
import asyncio
import dataclasses
from pathlib import Path

import pytest

pytest.importorskip("langgraph")
from langgraph.types import Command

from flow_fixtures import mutate
from synapse.flow import machine, simulate, store
from synapse.flow.validate import EVENTS_BY_TYPE
from synapse.workers import lines
from synapse.workers.flow_graph import build, graph_target, is_waiting
from test_flow_simulate import small_flow

FLOWS = Path(__file__).resolve().parents[1] / "flows"
DOCS = {"committed": lambda: store.read("lost_card_line", "v001", FLOWS), "example": mutate, "small": small_flow}


@pytest.mark.parametrize("name", DOCS)
def test_graph_edges_equal_machine_apply(name):
    doc = DOCS[name]()
    for sid, step in doc.steps.items():
        pos = dataclasses.replace(machine.start(doc, 0.0), step=sid, deadline_at=100.0)
        events = EVENTS_BY_TYPE[step.type] | step.on.keys() | {"bogus_event"}
        for event in events:
            try:
                expected = machine.apply(doc, pos, event, 1000.0).step  # past the deadline: timeout is due
            except machine.Refused:
                expected = None
            assert graph_target(doc, sid, event) == expected, (sid, event)


def test_graph_step_sequence_equals_machine_for_every_path_of_small_fixture_flows():
    for doc in (small_flow(), mutate()):
        for path in simulate.all_paths(doc):
            events = [next(e for e, t in doc.steps[a].on.items() if t == b) for a, b in zip(path, path[1:])]
            assert asyncio.run(_drive(doc, events)) == list(path)


async def _drive(doc, events):
    visited, todo = [], iter(events)

    async def effects(step_id, state):
        visited.append(step_id)
        return None if is_waiting(doc.steps[step_id]) or not doc.steps[step_id].on else next(todo)

    graph, cfg = build(doc, effects), {"configurable": {"thread_id": "t"}}
    out = await graph.ainvoke({"step": doc.start, "event": None, "seq": 0}, cfg)
    while "__interrupt__" in out:
        out = await graph.ainvoke(Command(resume=next(todo)), cfg)
    return visited



# --- the two engines on the same call-state (Task 10 Step 4)

import dataclasses as _dc  # noqa: E402

from synapse.callstate.flowstate import worker_deliverable  # noqa: E402
from synapse.flow import loader  # noqa: E402
from synapse.flow.graphview import graph_view  # noqa: E402
from synapse.workers.flow_direct import DirectEngine  # noqa: E402
from synapse.workers.flow_langgraph import LangGraphEngine  # noqa: E402
from test_flow_engine_langgraph import Rec  # noqa: E402
from test_worker_flow_engine import CALL, FakeSession, clock  # noqa: E402,F401 (clock is a fixture)

ENGINES = {"direct": DirectEngine, "langgraph": LangGraphEngine}
LOST = {v: loader.load_file(FLOWS / "lost_card_line" / f"{v}.yaml")[0] for v in ("v001", "v002")}


class MachineClient:
    """Call-state as the machine decides it (a fake clock): the flow routes the engines use, nothing else."""
    call_id = CALL

    def __init__(self, doc, step=None):
        self.doc, self.now, self.answers = doc, 1000.0, []
        self.pos = machine.start(doc, self.now)
        if step is not None:
            self.pos = _dc.replace(self.pos, step=step, transitions=2, effects_done=True)
        self.trace = [{"step": self.pos.step, "event": "start", "at": 0}]

    def view(self):
        step = self.doc.steps[self.pos.step]
        return {"line": "main", "flow": self.doc.flow, "version": "v1", "sha256": "ab" * 32, "step": self.pos.step,
                "type": step.type, "deadline_in": machine.deadline_in(self.pos, self.now) if hasattr(step, "timeout_s") else None,
                "turns": self.pos.turns, "seq": self.pos.transitions, "effects_done": self.pos.effects_done,
                "path": [dict(t) for t in self.trace[-50:]]}

    def move(self, event):
        self.pos = machine.apply(self.doc, self.pos, event, self.now)
        self.trace.append({"step": self.pos.step, "event": event, "at": 0})
        return self.view()

    async def get_flow_graph(self):
        return {"position": self.view(), "graph": graph_view(self.doc)}

    async def get_flow(self):
        return self.view()

    async def flow_event(self, event, from_step, seq):
        if not worker_deliverable(event) or self.doc.steps[self.pos.step].type == "action":
            self.answers.append(403)
            return {"refused": "not a worker event", "status": 403}
        try:
            r = self.move(event)
        except machine.Refused as e:
            self.answers.append(409)
            return {"refused": e.reason, "status": 409}
        self.answers.append(200)
        return r

    async def flow_turn(self):
        moved, over = machine.turn(self.doc, self.pos, self.now)
        self.pos = moved
        return self.move(over) if over else self.view()

    async def flow_entered(self, step):
        return {}

    async def flow_spoken(self, step, interrupted, chars, offered=False):
        return {}

    async def flow_hold(self, reason):
        return True


def _events(doc, path):
    return [next(e for e, t in doc.steps[a].on.items() if t == b) for a, b in zip(path, path[1:])]


async def run(kind, doc, events, step=None):
    """The events through one engine; what the engine held after each, what the machine held, the realiser's steps."""
    c, r = MachineClient(doc, step), Rec()
    e = ENGINES[kind](c, FakeSession(), r)
    await e.start()
    seen = [(e.view.step, e.view.seq, e.view.turns)]
    truth = [(c.pos.step, c.pos.transitions, c.pos.turns)]
    for ev in events:
        if ev == "turn":
            await e._post_turn()
        elif worker_deliverable(ev) and doc.steps[c.pos.step].type != "action":
            c.now += 10**6 if ev == "timeout" else 0
            await e.deliver(ev)
        else:
            await e.observed(c.move(ev))
        seen.append((e.view.step, e.view.seq, e.view.turns))
        truth.append((c.pos.step, c.pos.transitions, c.pos.turns))
    await e.aclose()
    return e, c, r, seen, truth


def _go(*a, **kw):
    return asyncio.run(run(*a, **kw))


@pytest.mark.parametrize("kind", ENGINES)
def test_same_step_sequence_for_every_path_of_small_fixture_flows(clock, kind):
    for doc in (small_flow(), mutate()):
        for path in simulate.all_paths(doc):
            e, c, r, seen, truth = _go(kind, doc, _events(doc, path))
            assert [s for s, _ in r.entered] == list(path), path
            assert e.holds == 0 and e.session.said in ([], [lines.LAPSE], [lines.TURN_LIMIT]), path


@pytest.mark.parametrize("kind", ENGINES)
@pytest.mark.parametrize("version", LOST)
def test_same_edge_witness_sequences_for_lost_card_flow(clock, kind, version):
    doc = LOST[version]
    witness = simulate._witnesses(doc)
    for sid, step in doc.steps.items():
        for event in step.on:
            events = [*witness[sid], event]
            e, c, r, seen, truth = _go(kind, doc, events)
            assert seen == truth and e.holds == 0, (sid, event)
            assert [s for s, _ in r.entered][-1] == step.on[event]


@pytest.mark.parametrize("kind", ENGINES)
@pytest.mark.parametrize("doc", [mutate(), LOST["v001"], LOST["v002"]], ids=["example", "v001", "v002"])
def test_same_refusals_for_every_event_not_in_step(clock, kind, doc):
    every = {"bogus_event", *(ev for evs in EVENTS_BY_TYPE.values() for ev in evs), "handoff_x", "confirm_x", "yes"}
    for sid, step in doc.steps.items():
        for event in sorted(every - step.on.keys()):
            if step.type == "action" and event in EVENTS_BY_TYPE["action"]:
                continue
            c, r = MachineClient(doc, sid), Rec()
            e = ENGINES[kind](c, FakeSession(), r)

            async def go():
                await e.start()
                before = (e.view.step, e.view.seq, c.pos)
                await e.deliver(event)
                await e.aclose()
                return before
            before = asyncio.run(go())
            expected = [] if not worker_deliverable(event) else [409 if step.type != "action" else 403]  # a non-worker event is refused before call-state
            assert c.answers == expected, (sid, event)
            assert (e.view.step, e.view.seq, c.pos) == before and e.holds == 0 and e.session.said == [], (sid, event)


@pytest.mark.parametrize("kind", ENGINES)
def test_same_position_after_each_event(clock, kind):
    for doc in (mutate(), LOST["v002"]):
        for path in simulate.all_paths(doc):
            events = []
            for step_id, event in zip(path, _events(doc, path)):
                events += ["turn"] * (doc.steps[step_id].type == "agent") + [event]  # a caller turn counts on agent steps
            e, c, r, seen, truth = _go(kind, doc, events)
            assert seen == truth, path
