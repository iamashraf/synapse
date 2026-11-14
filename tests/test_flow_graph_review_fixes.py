"""Task 11 opus-review fixes (M1, S1 to S5, N1 to N3): each test was written before its fix."""
import asyncio

from test_flow_engine_langgraph import P, Real, at, clock, d, lg  # noqa: F401 (clock is a fixture)

from synapse.callstate import flowstate


# --- M1

def test_unconfirm_restart_resyncs_without_a_hold(clock, tmp_path):
    """A call-state restart takes the position back from the action step to its confirm step with no move."""
    async def go():
        w = Real(tmp_path)
        await w.to_action_step()
        flowstate.unconfirm(w.app.state.calls[w.id]["flow"], w.clk())
        await w.engine.observed(await w.engine.client.get_flow())
        assert w.engine.view.step == "freeze_confirm" and w.engine.holds == 0 and w.engine.session.said == []
        assert await at(w.engine) == ("freeze_confirm__wait",)
        await w.engine.aclose()
    asyncio.run(go())
