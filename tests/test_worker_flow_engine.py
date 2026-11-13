"""Task 8a-2: the step realiser and the direct engine. The real call-state app in process (tests/session_harness.py),
the scripted model (tests/fake_llm.py); no network, no model."""
import asyncio
import re
from pathlib import Path
from types import SimpleNamespace

import pytest
from session_harness import harness, lost_card_harness

from livekit.agents import AgentTask
from synapse.flow import loader
from synapse.flow.catalogue import DEFAULT
from synapse.flow.graphview import graph_view
from synapse.workers import lines
from synapse.workers.flow_engine import PositionView
from synapse.workers.flow_steps import LINES, StepRealiser
from synapse.workers.front_door import FrontDoor
from synapse.workers.lost_card import LostCard

ROOT = Path(__file__).parent.parent / "flows" / "lost_card_line"
DOCS = {v: loader.load_file(ROOT / f"{v}.yaml")[0] for v in ("v001", "v002")}
DOC = DOCS["v002"]
GRAPH = graph_view(DOC)
VIEW = {"line": "main", "flow": "lost_card_line", "version": "v002", "sha256": "ab" * 32, "step": "front",
        "type": "agent", "deadline_in": 12.5, "turns": 0, "seq": 0, "effects_done": False, "path": []}


def pv(step="front", graph=GRAPH, **kw):
    node = next(n for n in graph["nodes"] if n["id"] == step)
    return PositionView.from_view({**VIEW, "step": step, "type": node["type"], **kw}, graph)


class StubEngine:
    """What the realiser asks of its engine: the step of a node, from the cached graph."""
    def __init__(self, doc=DOC):
        self.doc = doc

    def agent_step(self, step_id):
        return self.doc.steps[step_id]


def realiser(client=None):
    r = StepRealiser(client or Posts())
    r.engine = StubEngine()
    return r


class Posts:
    def __init__(self):
        self.entered = []

    async def flow_entered(self, step):
        self.entered.append(step)
        return {}


def settle(h, n=20):
    async def go():
        for _ in range(n):
            await asyncio.sleep(0.01)
    h.runner.run(go())


def enter(h, r, view, **kw):
    h.runner.run(r.enter(view, h.session, **kw))
    settle(h)


# --- the lines table

def test_lines_table_matches_existing_texts():
    assert set(LINES) == set(DEFAULT.line_ids)
    for line_id, text in LINES.items():
        assert text == getattr(lines, line_id) and text
    ids = {i for doc in DOCS.values() for s in doc.steps.values() for i in
           [getattr(s, "entry_line", None), getattr(s, "line", None), *s.lines.values()] if i}
    assert ids <= set(LINES) | {b.id for b in DEFAULT.built}
    assert LINES["GREETING"] == lines.GREETING


# --- agent steps

def test_same_agent_other_step_keeps_the_live_agent_and_follows_its_tools(tmp_path):
    h = lost_card_harness(tmp_path, start=lambda **k: LostCard(step=DOC.steps["lost_card"], **k))
    live = h.session.current_agent
    r = realiser(h.deps.client)
    other = DOC.model_copy(deep=True)  # the same agent, one tool fewer
    other.steps["lost_card"].tools = ["list_cards"]
    r.engine = StubEngine(other)
    enter(h, r, pv("lost_card", effects_done=True, seq=3))
    assert h.session.current_agent is live
    assert {t.id for t in live.tools} == {"list_cards", "transfer", "step_refused"}


def test_position_on_another_agent_builds_that_agent_once_with_its_step(tmp_path):
    h = harness(tmp_path, start=lambda **k: FrontDoor(step=DOC.steps["front"], **k))
    r = realiser()
    enter(h, r, pv("lost_card", effects_done=True, seq=2))
    agent = h.session.current_agent
    assert isinstance(agent, LostCard) and agent._step == DOC.steps["lost_card"]
    assert {t.id for t in agent.tools} == {"list_cards", "request_freeze", "recall_memory", "transfer", "step_refused"}


def test_first_step_builds_the_session_start_agent(tmp_path):
    h = harness(tmp_path)
    r = realiser()
    h.runner.run(r.enter(pv("lost_card", seq=2), h.session, first=True))
    assert isinstance(r.first_agent, LostCard) and r.first_agent._step == DOC.steps["lost_card"]


def test_running_confirmation_is_not_replaced(tmp_path):
    h = lost_card_harness(tmp_path, start=lambda **k: LostCard(step=DOC.steps["lost_card"], **k))
    task = AgentTask.__new__(AgentTask)
    h.session.__class__ = type("S", (h.session.__class__,), {"current_agent": property(lambda s: task)})
    r = realiser()
    updated = []
    h.session.update_agent = updated.append
    enter(h, r, pv("lost_card", seq=5))
    assert updated == []


# --- the entry line

def test_entry_line_is_said_once_at_the_start_and_entered_is_posted_after_it(tmp_path):
    h = harness(tmp_path, start=lambda **k: FrontDoor(step=DOC.steps["front"], **k))
    n = len(h.says)
    posts = Posts()
    r = realiser(posts)
    h.runner.run(r.entry(pv("front"), h.session))
    settle(h)
    assert [s.text for s in h.says[n:]] == [lines.GREETING] and posts.entered == ["front"]


def test_redispatch_with_effects_done_does_not_repeat_greeting(tmp_path):
    h = harness(tmp_path, start=lambda **k: FrontDoor(step=DOC.steps["front"], **k))
    n = len(h.says)
    posts = Posts()
    h.runner.run(realiser(posts).entry(pv("front", effects_done=True), h.session))
    settle(h)
    assert len(h.says) == n and posts.entered == []


def test_hand_back_to_front_does_not_greet(tmp_path):
    # seq > 0 and effects_done false: front is entered by handoff_front_door, which says its own lines
    h = harness(tmp_path, start=lambda **k: FrontDoor(step=DOC.steps["front"], **k))
    n = len(h.says)
    posts = Posts()
    h.runner.run(realiser(posts).entry(pv("front", seq=2), h.session))
    settle(h)
    assert len(h.says) == n and posts.entered == ["front"]


# --- the end step

def test_end_step_speaks_line_then_shuts_down(tmp_path):
    graph = {**GRAPH, "nodes": [*GRAPH["nodes"], {"id": "farewell", "type": "end", "line": "MODEL_CLOSING"}]}
    h = harness(tmp_path, start=lambda **k: FrontDoor(step=DOC.steps["front"], **k))
    order = []
    say, shutdown = h.session.say, h.session.shutdown
    h.session.say = lambda t, **kw: (order.append(("say", t)), say(t, **kw))[1]
    h.session.shutdown = lambda **kw: order.append(("shutdown", kw))
    h.runner.run(realiser().enter(pv("farewell", graph, effects_done=True), h.session))
    assert order == [("say", lines.MODEL_CLOSING), ("shutdown", {"drain": True})]


def test_end_step_without_line_just_shuts_down(tmp_path):
    h = harness(tmp_path, start=lambda **k: FrontDoor(step=DOC.steps["front"], **k))
    calls = []
    h.session.shutdown = lambda **kw: calls.append(kw)
    h.runner.run(realiser().enter(pv("bye"), h.session))
    assert calls == [{"drain": True}]

