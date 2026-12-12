"""A turn taken by a task or a holding agent is screened under the pinned policy the owning agent last synced, as its own
turns are: a pinned policy's extra cue masks it, the code default does not."""
from types import SimpleNamespace

from livekit.agents import llm
from synapse.guard import cue_state
from synapse.guard.vocab import compile_vocab, default_policy
from synapse.workers.common import call_vocab, guard_turn_held, remember_policy

POLICY = {**default_policy(), "cues": [*default_policy()["cues"], "zebra"]}


def deps(policy=True):
    d = SimpleNamespace(call_id="c9")
    if policy:
        remember_policy(d, "standard", (), compile_vocab(POLICY), "v003")
    return d


def said(d):
    cue_state.d.clear()
    m = llm.ChatMessage(role="user", content=["my zebra is 12"])
    guard_turn_held(m, d)
    return m.text_content


def test_a_held_turn_uses_the_pinned_policys_cues():
    assert "12" not in said(deps())
    assert "12" in said(deps(False))  # no policy remembered: the code default


def test_the_remembered_vocab_is_what_the_other_maskers_use():
    assert call_vocab(deps()) is compile_vocab(POLICY) and call_vocab(SimpleNamespace()) is None
