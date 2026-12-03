"""masking-r4: the cue window end to end (agent hook, POST/PATCH transcript, chat inbound), filler, and the extra cues."""
import asyncio
from types import SimpleNamespace

import pytest
from livekit.agents import llm

from synapse.guard import cue_state, mask_display
from synapse.workers.base import resolve
from test_callstate_store import client, make_app
from tests.test_callstate_chat_inbound import chat_call
from tests.test_callstate_staff_wiring import build, new, w

W = "[number withheld]"


@pytest.fixture(autouse=True)
def clean():
    cue_state.d.clear()
    yield
    cue_state.d.clear()


def test_the_agent_turn_hook_passes_the_call_id_into_the_cue_state(monkeypatch):
    """Mutant M5: base.py guard_turn(new_message) without the call id. Driven through on_user_turn_completed."""
    agent = resolve("front_door")()
    deps = SimpleNamespace(call_id="c1", mode="active", digit_pace=None, offer_open=None, evidence=SimpleNamespace(turn_ended=lambda _message: None), engine=None,
                           client=SimpleNamespace())
    monkeypatch.setattr(type(agent), "session", property(lambda self: SimpleNamespace(userdata=deps)))
    mask_display("please say your PIN", "c1")  # the agent's line, stepped by the worker's item handler

    async def go():
        out = []
        for t in ("four eight", "two one"):
            msg = llm.ChatMessage(role="user", content=[t])
            await agent.on_user_turn_completed(llm.ChatContext(), msg)
            out.append(msg.content[0])
        return out
    out = asyncio.run(go())
    assert out == [W, W]


def test_filler_lines_do_not_drain_the_window():
    lines = ["What's your PIN?", "hold on", "No problem, take your time.", "ok got it", "Go ahead.", "four eight", "two one"]
    assert [mask_display(t, "c") for t in lines][-2:] == [W, W]


def test_number_lines_still_end_the_window():  # the bound stays: 4 number lines (or 30 s)
    mask_display("your pin", "c")
    assert [mask_display("it was one", "c") for _ in range(5)] == [f"it was {W}"] * 4 + ["it was one"]  # a digits-only line has its own 12-line count


@pytest.mark.parametrize("cue", ["What are the last four digits of your card?", "Please read me the security number",
                                 "Can you give me the four digits?", "Read me the card number digits", "your card digits please"])
def test_new_cues_mask_the_pieces(cue):
    mask_display(cue, "c")
    assert [mask_display(t, "c") for t in ("four eight", "two one")] == [W, W]


def test_without_a_cue_the_same_pieces_stay_readable():
    assert [mask_display(t, "c") for t in ("four eight", "two one")] == ["four eight", "two one"]


def stored(app, call):
    return [l["text"] for l in app.state.calls[call["call_id"]]["transcript"]]


def test_post_transcript_route_uses_the_cue_state(tmp_path, monkeypatch):
    """Mutant M3: transcript_routes.py POST without call_id."""
    app, c, _ = build(tmp_path, monkeypatch)
    call = new(c, app)
    for seq, (who, text) in enumerate([("agent", "please say your PIN"), ("caller", "four eight"), ("caller", "two one")]):
        assert c.post(f"/calls/{call['call_id']}/transcript", json={"who": who, "text": text, "seq": seq}, headers=w(call)).status_code == 204
    assert stored(app, call)[1:] == [W, W]


def test_patch_finalisation_uses_the_cue_state(tmp_path, monkeypatch):
    """The PATCH update_line path: a line finalised through PATCH is masked by the live cue."""
    app, c, _ = build(tmp_path, monkeypatch)
    call = new(c, app)
    url = f"/calls/{call['call_id']}/transcript"
    c.post(url, json={"who": "agent", "text": "please say your PIN", "seq": 0}, headers=w(call))
    c.post(url, json={"who": "caller", "text": "four", "seq": 1, "final": False}, headers=w(call))
    assert c.patch(f"{url}/1", json={"text": "four eight", "final": True}, headers=w(call)).status_code == 204
    assert stored(app, call)[1] == W


def test_chat_inbound_uses_the_cue_state(tmp_path):
    """Mutant M4: store.py add_inbound_chat without call_id."""
    app = make_app(tmp_path)
    call = chat_call(app)
    s = app.state.store
    s.add_inbound_chat(call["call_id"], "what is my pin? ok it is coming")
    s.add_inbound_chat(call["call_id"], "four eight")
    s.add_inbound_chat(call["call_id"], "two one")
    assert [r[0] for r in s.conn.execute("SELECT text FROM chat_inbound ORDER BY id")][1:] == [W, W]


def test_the_turn_hook_without_a_session_masks_without_cue_state():
    agent = resolve("front_door")()  # no session: .session raises RuntimeError
    msg = llm.ChatMessage(role="user", content=["my pin is 4821"])
    asyncio.run(agent.on_user_turn_completed(llm.ChatContext(), msg))
    assert "4821" not in msg.content[0]
