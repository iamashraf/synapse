"""Task 11a: agent_mismatch, and the resume cases not already covered by test_flow_engine_langgraph.py
(test_resume_after_start_at_a_recorded_step there covers the restart, effects-not-done and effects-done cases)."""
import asyncio

from session_harness import harness, lost_card_harness
from test_flow_engine_langgraph import P, at, lg
from test_worker_flow_engine import DOC, clock, d, enter, pv, realiser, StubEngine  # noqa: F401 (clock is a fixture)

from synapse.workers.front_door import FrontDoor
from synapse.workers.lost_card import LostCard


class HoldEngine(StubEngine):
    def __init__(self):
        super().__init__()
        self.holds = []

    async def hold(self, reason):
        self.holds.append(reason)


def test_agent_mismatch_holds_and_moves_nothing(tmp_path):
    """A non-handoff move onto an agent step another agent serves: LiveKit's live agent is not the step's agent."""
    h = lost_card_harness(tmp_path, start=lambda **k: LostCard(step=DOC.steps["lost_card"], **k))
    live, updated = h.session.current_agent, []
    h.session.update_agent = updated.append
    said, r = len(h.says), realiser()
    r.engine = HoldEngine()
    enter(h, r, pv("front", effects_done=False, seq=3, path=[{"step": "front", "event": "timeout"}]))
    assert r.engine.holds == ["agent_mismatch"] and updated == [] and h.session.current_agent is live
    assert len(h.says) == said  # no entry line, no entered post
    enter(h, r, pv("front", effects_done=True, seq=4, path=[{"step": "front", "event": "handoff_front_door"}]))
    assert r.engine.holds == ["agent_mismatch"] and len(updated) == 1  # a handoff is no mismatch: the agent is swapped
