"""An unexpected error in a turn hook: the library would log it and drop the turn in silence (agent_activity.py:2920-2927).
The caller hears a fixed line instead, a run of them goes to a person, and StopResponse stays control flow."""
import asyncio
import logging
from types import SimpleNamespace

import pytest
from session_harness import lost_card_harness

from livekit.agents import StopResponse
from synapse.workers import human, lines
from synapse.workers.base import SynapseAgent
from synapse.workers.human import StaffOnCall, turn_hook


def _break_hook(monkeypatch, exc):
    async def boom(self, turn_ctx, *args, **kw):
        raise exc
    monkeypatch.setattr(SynapseAgent, "_tell_verification", boom)


def said(h):
    return [s.text for s in h.says]


def test_a_failing_hook_says_the_trouble_line_and_never_asks_the_model(tmp_path, monkeypatch, caplog):
    spans = []
    monkeypatch.setattr(human, "emit_span", lambda name, attrs, call_id="": spans.append(name))
    _break_hook(monkeypatch, RuntimeError("C1234 card 4011"))
    h = lost_card_harness(tmp_path, responses=[])
    requests = len(h.llm.requests)
    with caplog.at_level(logging.WARNING):
        h.run("my cards")
    assert said(h)[-1] == lines.MODEL_TROUBLE and len(h.llm.requests) == requests
    assert spans == ["turn.hook_error"]
    assert "RuntimeError" in caplog.text and "4011" not in caplog.text and "C1234" not in caplog.text


def test_failing_hooks_in_a_row_hand_the_call_to_a_person(tmp_path, monkeypatch):
    _break_hook(monkeypatch, RuntimeError("down"))
    h = lost_card_harness(tmp_path, responses=[])

    async def escalate(trigger, reason, attachment=None):
        return {"eid": "e1", "mode": "waiting", "directives": []}
    h.deps.client.escalate = escalate
    h.deps.staff = StaffOnCall()
    limit = h.session.conn_options.max_unrecoverable_errors
    for _ in range(limit):
        h.run("my cards")
    texts = said(h)
    assert texts.count(lines.MODEL_TROUBLE) == limit - 1 and lines.FAULT_HANDOFF in texts and h.deps.fault is not None


class _Agent:
    def __init__(self, exc):
        self.exc, self.session = exc, SimpleNamespace(
            userdata=SimpleNamespace(call_id="c1", fault=None, failures=SimpleNamespace(streak=0), lines=lines, lost_chat_line=None),
            conn_options=SimpleNamespace(max_unrecoverable_errors=3), say=lambda text, **kw: self.said.append(text))
        self.said = []

    @turn_hook
    async def on_user_turn_completed(self, turn_ctx, new_message):
        raise self.exc


def test_stop_response_still_propagates_and_says_nothing():
    a = _Agent(StopResponse())
    with pytest.raises(StopResponse):
        asyncio.run(a.on_user_turn_completed(None, None))
    assert a.said == [] and a.session.userdata.failures.streak == 0


def test_an_unexpected_error_becomes_a_stop_with_the_line():
    a = _Agent(ValueError("x"))
    with pytest.raises(StopResponse):
        asyncio.run(a.on_user_turn_completed(None, None))
    assert a.said == [lines.MODEL_TROUBLE] and a.session.userdata.failures.streak == 1


def test_a_broken_failure_path_still_stops_the_turn():
    a = _Agent(ValueError("x"))
    a.session.userdata = None  # nothing to read: the path itself fails, the turn must still stop, never raise something else
    with pytest.raises(StopResponse):
        asyncio.run(a.on_user_turn_completed(None, None))


def test_on_a_faulted_call_the_error_takes_the_faulted_turn_path(monkeypatch):
    seen = []
    monkeypatch.setattr(human, "fault_turn", lambda deps, session: seen.append(deps.call_id))
    a = _Agent(ValueError("x"))
    a.session.userdata.fault = object()
    with pytest.raises(StopResponse):
        asyncio.run(a.on_user_turn_completed(None, None))
    assert seen == ["c1"] and a.said == [] and a.session.userdata.failures.streak == 0
