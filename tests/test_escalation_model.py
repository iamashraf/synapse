import dataclasses

import pytest
from pydantic import ValidationError

from synapse.escalation import model as m


@pytest.mark.parametrize("state,mode", [
    ("queued", "waiting"), ("offered", "waiting"), ("connecting", "waiting"),
    ("live", "passive"), ("returned", "active"), ("unstaffed", "active"), ("closed", "active")])
def test_mode_of_every_state(state, mode):
    assert m.mode_of(state) == mode


def test_open_and_final_states_are_disjoint_and_cover_all():
    assert not m.OPEN_STATES & m.FINAL_STATES
    assert m.OPEN_STATES | m.FINAL_STATES == set(m.State.__args__)


def test_line_keys_are_the_closed_set():
    assert m.LINE_KEYS == ("queued", "reassure", "nobody", "outside_hours", "timeout", "accepted", "back_to_ai")
    assert set(m.LineKey.__args__) == set(m.LINE_KEYS)


def test_models_are_frozen_and_forbid_extra():
    q = m.Directive(call_id="c", seq=1, eid="e", key="queued", ts=1.0)
    with pytest.raises(dataclasses.FrozenInstanceError):
        q.seq = 2
    with pytest.raises(TypeError):
        m.Directive(call_id="c", seq=1, eid="e", key="queued", ts=1.0, extra=1)
    with pytest.raises(ValidationError):
        m.PresenceEvent(user="u", state="ready", reason=None, team=None, extra=1)


def test_nohooks_mint_token_raises_media_unavailable():
    with pytest.raises(m.MediaUnavailable):
        m.NoHooks().mint_token("c", "u")
    m.NoHooks().revoke_token("c", "u")
    m.NoHooks().on_live("c", "u")
    m.NoHooks().on_returned("c", "timeout")


def test_skills_are_the_console_skill_list():
    from synapse.escalation.model import SKILLS
    assert SKILLS == ("cards", "accounts", "disputes", "lending", "knowledge")
