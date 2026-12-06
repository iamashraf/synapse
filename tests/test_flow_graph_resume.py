"""Task 11a: agent_mismatch, and the resume cases not already covered by test_flow_engine_langgraph.py
(test_resume_after_start_at_a_recorded_step there covers the restart, effects-not-done and effects-done cases)."""
import pytest

pytest.importorskip("langgraph")
import asyncio

from session_harness import lost_card_harness
from test_flow_engine_langgraph import P, at, lg
from test_worker_flow_engine import DOC, StubEngine, clock, d, enter, pv, realiser  # noqa: F401 (clock is a fixture)
from test_worker_flow_steps import FakeClient as StepsClient, FakeSession as StepsSession, fixture as steps_fixture

from synapse.workers.flow_graph import graph_target
from synapse.workers.flow_langgraph import LangGraphEngine
from synapse.workers.flow_steps import StepRealiser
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


# --- resume and replay (the restart cases are test_resume_after_start_at_a_recorded_step in test_flow_engine_langgraph.py)

def test_observed_after_handoff_moves_graph_to_new_step_without_desync(clock):
    async def go():
        e, c, r, visited = lg()
        await e.start()
        await e.observed(d("lost_card", seq=1, effects_done=False, path=P(("lost_card", "handoff_lost_card"))))
        assert e.holds == 0 and visited == ["lost_card"] and await at(e) == ("lost_card__wait",)
        assert r.entered == [("front", True), ("lost_card", False)] and e.session.said == []
        await e.aclose()
    asyncio.run(go())


def test_confirm_wait_resumes_with_classified_outcome(clock):
    async def go():
        e, c, r, visited = lg(flow=d("freeze_confirm", seq=2, deadline_in=100.0, effects_done=True))
        await e.start()
        assert await at(e) == ("freeze_confirm__wait",) and visited == []
        await e.observed(d("lost_card", seq=3, path=P(("lost_card", "unclear"))))  # the classified outcome
        assert e.holds == 0 and await at(e) == ("lost_card__wait",)
        await e.aclose()
        # raw caller text is no event: the compiled router refuses it, and call-state's move on it is a mismatch
        assert graph_target(DOC, "freeze_confirm", "yes please freeze my card") is None
        e, c, r, visited = lg(flow=d("freeze_confirm", seq=2, deadline_in=100.0, effects_done=True))
        await e.start()
        await e.observed(d("lost_card", seq=3, path=P(("lost_card", "yes please freeze my card"))))
        assert e.holds == 1 and visited == []
        await e.aclose()
    asyncio.run(go())


class SpokenClient(StepsClient):
    """A call-state whose say step was already spoken: the position is the same, effects_done is true."""
    def _view(self):
        return {**super()._view(), "effects_done": True}


def test_say_already_spoken_is_not_repeated_after_resume(clock):
    async def go():
        client = SpokenClient(steps_fixture(required=True))
        session = StepsSession()
        e = LangGraphEngine(client, session, StepRealiser(client))
        await e.start()
        for _ in range(30):
            await asyncio.sleep(0)
        assert session.said == [] and [x[1] for x in client.calls if x[0] == "event"] == ["ok"]  # on to the next step
        assert e.view.step == "pick"
        await e.aclose()
    asyncio.run(go())


# --- FlowState is checked where call-state's view enters the graph

def spy_graph(monkeypatch):
    """Every aupdate_state and resume the compiled graph is given, recorded."""
    from synapse.workers import flow_langgraph
    seen, real = [], flow_langgraph.build

    def build(*a, **kw):
        g = real(*a, **kw)
        update, invoke = g.aupdate_state, g.ainvoke

        async def aupdate_state(cfg, values, **k):
            seen.append(("update", values))
            return await update(cfg, values, **k)

        async def ainvoke(inp, cfg, **k):
            if inp is not None:
                seen.append(("resume", inp.resume))
            return await invoke(inp, cfg, **k)
        g.aupdate_state, g.ainvoke = aupdate_state, ainvoke
        return g
    monkeypatch.setattr(flow_langgraph, "build", build)
    return seen


@pytest.mark.parametrize("flow", [d("front", seq="3"), {**d("lost_card", seq=2), "step": "nowhere"}])
def test_a_bad_view_is_refused_before_the_graph_state_is_set(clock, monkeypatch, flow):
    from synapse.workers.flow_engine import FlowRefused
    seen = spy_graph(monkeypatch)

    async def go():
        e, c, r, visited = lg(flow=flow)
        with pytest.raises(FlowRefused) as refused:
            await e.start()
        assert refused.value.args[0] == "bad_state" and seen == [] and r.entered == []
        await e.aclose()
    asyncio.run(go())


def test_a_resume_event_that_is_not_text_is_refused(clock, monkeypatch):
    seen = spy_graph(monkeypatch)

    async def go():
        e, c, r, visited = lg()
        await e.start()
        assert seen[0][0] == "update"
        await e.observed(d("lost_card", seq=1, effects_done=False, path=[{"step": "lost_card", "event": 5, "at": 1}]))
        assert e.holds == 1 and [s for s in seen if s[0] == "resume"] == []
        await e.aclose()
    asyncio.run(go())
