"""Low-finding fixes in the flow workers: an unreachable step refused, a closed engine's driver awaited, a stopped
engine's task waiter ended, an unknown entry line spoken as the greeting, a held turn screened at the call's level."""
import asyncio
from types import SimpleNamespace

import pytest

pytest.importorskip("langgraph")
from test_flow_engine_langgraph import lg
from test_worker_flow_engine import StubEngine, clock, d, pv  # noqa: F401 (clock is a fixture)

from synapse.workers import flow_steps
from synapse.workers.common import held_screen
from synapse.workers.flow_engine import FlowRefused
from synapse.workers.flow_langgraph import _Drive
from synapse.workers.flow_steps import StepRealiser


def test_a_step_no_edge_leads_to_is_refused_not_unpacked(clock):
    async def go():
        e, *_ = lg()
        await e.start()
        e._before = lambda step: None
        with pytest.raises(FlowRefused) as refused:
            await e._resync(_Drive(pv("lost_card", effects_done=False), False))
        assert refused.value.args[0] == "bad_state"
        await e.aclose()
    asyncio.run(go())


def test_aclose_waits_for_the_driver_to_stop(clock):
    async def go():
        e, *_ = lg()
        await e.start()
        await e.aclose()
        assert e._driver.cancelled()
    asyncio.run(go())


def test_a_stopped_engine_ends_the_wait_for_a_task(monkeypatch):
    class Task:
        pass
    monkeypatch.setattr(flow_steps, "AgentTask", Task)
    r = StepRealiser(SimpleNamespace(call_id="c"))
    r.engine = SimpleNamespace(_stopped=True, view=SimpleNamespace(type="end"))
    asyncio.run(asyncio.wait_for(r._realign(SimpleNamespace(current_agent=Task())), 1))
    assert r._task_wait is False


def test_an_unknown_entry_line_is_the_greeting():
    said, posted = [], []

    async def say(text):
        said.append(text)

    async def entered(step, after=None):
        await after
    r = StepRealiser(SimpleNamespace(call_id="c"))
    r.entered = entered

    async def go():
        await r.entry(pv("front", entry_line="NO_SUCH_LINE", effects_done=False), SimpleNamespace(say=say))
        await asyncio.gather(*r.background)
    asyncio.run(go())
    assert said == [flow_steps.LINES["GREETING"]]


def test_a_held_turn_is_screened_at_the_calls_level():
    text = "see https://example.com/x"
    assert not held_screen(SimpleNamespace(), text).flagged
    assert held_screen(SimpleNamespace(screen_policy=("strict", (), None, "")), text).flagged


def test_the_fault_line_goes_through_the_guarded_say_when_nobody_can_come(monkeypatch):
    from synapse.workers.escalation_lines import NO_COLLEAGUE
    from synapse.workers.human import end_call_no_colleague
    posted = []
    deps = SimpleNamespace(lost_chat_line=posted.append, fault=None, engine=SimpleNamespace(), end_hint="",
                           lines=SimpleNamespace(NO_COLLEAGUE=NO_COLLEAGUE))
    session = SimpleNamespace(current_agent=SimpleNamespace(_step=SimpleNamespace(tools=(), on={"handoff_human": "x"})),
                              say=lambda *a, **k: pytest.fail("a lost chat reads the line, the session does not say it"))
    deps.client = SimpleNamespace(get_flow=lambda: asyncio.sleep(0, {"refused": "x"}))
    deps.engine.deliver = lambda *a, **k: asyncio.sleep(0)
    deps.engine.observed = deps.engine.deliver
    deps.mode = "active"
    from synapse.workers import human
    monkeypatch.setattr(human, "note_end", lambda *a, **k: None)
    asyncio.run(end_call_no_colleague(deps, session))
    assert posted == [NO_COLLEAGUE]


def test_a_finished_segment_list_is_bounded():
    from synapse.workers.live_transcript import DONE_KEEP, PartialPoster
    p = PartialPoster(SimpleNamespace())
    for i in range(DONE_KEEP + 50):
        p.finish("agent", f"seg{i}")
    assert len(p.done) == DONE_KEEP and "seg0" not in p.done and f"seg{DONE_KEEP + 49}" in p.done
    p.put("agent", f"seg{DONE_KEEP + 49}", "late words")
    assert p.slots == {}


def test_an_mcp_timeout_is_a_read_timeout_not_a_refused_connection(monkeypatch):
    import httpx
    from synapse.workers import mcp_tools

    async def timed_out(*a, **k):
        raise httpx.ReadTimeout("slow")
    monkeypatch.setattr(mcp_tools, "mcp_call", timed_out)
    relay = mcp_tools.BankRelay(SimpleNamespace(), "http://mcp/")
    req = httpx.Request("POST", "http://cs/calls/c1/action/freeze_card", json={})
    with pytest.raises(httpx.ReadTimeout):
        asyncio.run(relay.handle_async_request(req))


def test_the_livekit_privates_the_workers_read_still_exist():
    import importlib
    from livekit.agents.voice import io, speech_handle
    assert hasattr(importlib.import_module("livekit.agents.voice.agent_activity"), "_SpeechHandleContextVar")
    assert isinstance(getattr(io.AudioOutput, "_pending_playback_count", None), property)
    assert "_interrupt_source" in speech_handle.SpeechHandle.__init__.__code__.co_names
