"""Cue state is parsed once and cannot drop a transcript line; every typed/spoken path passes the call id."""
import time
from types import SimpleNamespace

import pytest

from synapse.guard import _CueState, cue_state, mask_display
from tests.test_chat_channel import _turns

W = "[number withheld]"


@pytest.fixture(autouse=True)
def clean():
    cue_state.d.clear()
    yield
    cue_state.d.clear()


def test_garbage_env_falls_back_to_defaults(monkeypatch):
    for k in ("SYNAPSE_CUE_LINES", "SYNAPSE_CUE_SECONDS", "SYNAPSE_CUE_CALLS"):
        monkeypatch.setenv(k, "garbage")
    s = _CueState()
    s.step("c", "say your pin")
    assert s.d["c"][0] == 4 and s.lines == 4 and s.seconds == 30 and s.max_calls == 10000


def test_env_is_read_once_at_construction(monkeypatch):
    monkeypatch.setenv("SYNAPSE_CUE_LINES", "2")
    s = _CueState()
    monkeypatch.setenv("SYNAPSE_CUE_LINES", "9")
    s.step("c", "say your pin")
    assert s.d["c"][0] == 2


def test_the_ttl_runs_on_the_injected_clock_and_defaults_to_monotonic(monkeypatch):
    assert _CueState().clock is time.monotonic
    t = [0.0]
    monkeypatch.setattr(cue_state, "clock", lambda: t[0])
    mask_display("say your pin", "c")
    t[0] = 29
    assert mask_display("four eight", "c") == W
    t[0] = 31
    assert mask_display("two one", "c") == "two one"


@pytest.mark.parametrize("cue", ["the card number is next", "read the long number on the front", "the card digits please"])
def test_card_number_cues_open_the_window(cue):
    mask_display(cue, "c")
    assert mask_display("four eight", "c") == W


def test_a_failing_cue_step_does_not_drop_the_agent_line(monkeypatch):
    def boom(*a):
        raise ValueError("garbage")
    monkeypatch.setattr(cue_state, "step", boom)
    got = _turns(monkeypatch, "voice", [("agent", "say your pin"), ("audio", "hello")])
    assert got == [("agent", "voice"), ("caller", "voice")]


def test_a_non_str_text_content_does_not_raise_or_drop_the_line(monkeypatch):
    got = _turns(monkeypatch, "voice", [("agent", b"say your pin"), ("audio", "hello")])
    assert got == [("agent", "voice"), ("caller", "voice")]


def test_confirm_passes_the_call_id_to_guard_turn(monkeypatch):
    from synapse.workers import common, confirm
    seen = []
    # confirm screens through guard_turn_held, which reads call_id off userdata and calls common.guard_turn
    monkeypatch.setattr(common, "guard_turn", lambda m, call_id=None, *a, **kw: seen.append(call_id) or False)
    task = confirm.ConfirmedAction.__new__(confirm.ConfirmedAction)
    sess = SimpleNamespace(userdata=SimpleNamespace(call_id="c9", evidence=SimpleNamespace(turn_ended=lambda _message: None)))
    monkeypatch.setattr(type(task), "session", property(lambda self: sess), raising=False)
    task._watch, task._heard = None, []
    msg = SimpleNamespace(text_content="my pin is coming", content=[])
    import asyncio
    task._decide, task._finish = lambda text: "no", lambda outcome: None  # the steps after the guard call, built here
    monkeypatch.setattr(confirm, "keep_held_turn", lambda *a: None)
    with pytest.raises(confirm.StopResponse):  # the handler always ends by stopping the framework's own reply
        asyncio.run(task._handle_answer(msg))
    assert seen and seen[0] == "c9"


def test_chat_inbound_passes_the_call_id_to_mask_display(monkeypatch):
    import asyncio

    from synapse.workers import chat_inbound
    seen = []
    monkeypatch.setattr(chat_inbound, "mask_display", lambda t, call_id=None, **kw: seen.append(call_id) or t)
    sess = SimpleNamespace(userdata=SimpleNamespace(call_id="c9"), on=lambda *a: None, off=lambda *a: None)
    r = chat_inbound.ChatReader(SimpleNamespace(typed_ids=set()), sess, lambda w, t: True)
    asyncio.run(r.handle({"id": 1, "text": "hi"}))
    assert seen and seen[0] == "c9"
