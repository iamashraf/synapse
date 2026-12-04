"""A caller turn whose hook raises StopResponse is dropped by the framework (agent_activity.py: `except StopResponse:
return`, no conversation_item_added). Each such turn of ours is still sent to the transcript listener, masked, and never
added to the agent's context or the session history. The verification steps (verify.py) keep recording nothing."""
from types import SimpleNamespace

import pytest
from livekit.agents import StopResponse, llm

from synapse.workers.flow_steps import Holding
from synapse.workers.front_door import FrontDoor

pytestmark = pytest.mark.anyio
SAID = "the one ending 4821 please"


@pytest.fixture
def anyio_backend():
    return "asyncio"


def wire(agent_cls, monkeypatch, mode="active"):
    emitted, history = [], []

    async def guard_flag(kind, rules=()):
        pass
    deps = SimpleNamespace(mode=mode, digit_pace=None, offer_open=None, call_id="c" * 32, client=SimpleNamespace(guard_flag=guard_flag),
                           evidence=SimpleNamespace(turn_ended=lambda _message: None),
                           engine=SimpleNamespace(turn_completed=lambda t: True))
    session = SimpleNamespace(userdata=deps, _conversation_item_added=history.append,
                              emit=lambda name, ev: emitted.append((name, ev.item)))
    monkeypatch.setattr(agent_cls, "session", session)
    return agent_cls(), emitted, history


@pytest.mark.parametrize("agent_cls", [FrontDoor, Holding])
async def test_a_collect_answer_is_recorded_masked_for_people_only(monkeypatch, agent_cls):
    a, emitted, history = wire(agent_cls, monkeypatch)
    msg = llm.ChatMessage(role="user", content=[SAID])
    with pytest.raises(StopResponse):
        await a.on_user_turn_completed(llm.ChatContext(), msg)
    assert [n for n, _ in emitted] == ["conversation_item_added"] and emitted[0][1] is msg
    assert "4821" not in msg.text_content and "ending" in msg.text_content
    assert history == [] and msg not in a.chat_ctx.items


async def test_a_held_turn_keeps_its_record_path(monkeypatch):
    a, emitted, history = wire(FrontDoor, monkeypatch, mode="waiting")
    msg = llm.ChatMessage(role="user", content=[SAID])
    with pytest.raises(StopResponse):
        await a.on_user_turn_completed(llm.ChatContext(), msg)
    assert history == [msg] and emitted == []  # as before: the queue's own record (history and context)
