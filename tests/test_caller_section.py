"""Caller data stays after CALLER_SECTION in every agent's real instructions, so a static-caching role never caches it."""
import importlib
import json
import pkgutil
from types import SimpleNamespace

import pytest
from fake_llm import say
from session_harness import harness
from test_verification_note import system_text

import synapse
from synapse import specialists
from synapse.providers.config import ConfigError, ProvidersConfig
from synapse.providers.factory import CALLER_SECTION, _cached_system, _with_role_settings
from synapse.providers.registry import Providers
from synapse.workers import lines, providers_wiring
from synapse.workers.base import SynapseAgent
from synapse.workers.front_door import FrontDoor

# from the fixtures: the verified customer C1001, card_last4 1111, and call-state's two cards
CALLER_WORDS = ("card-1", "card-2", "1111", "2222", "C1001", "card ending")
NOTES = [lines.verification_note(t) for t in specialists.TIERS]


def _all_subclasses(cls):
    for c in cls.__subclasses__():
        yield c
        yield from _all_subclasses(c)


def agent_classes():
    """From the registry (specialists.SPECIALISTS), plus the front door."""
    found = [FrontDoor] + [getattr(importlib.import_module(m), c) for m, c in (s.agent.split(":") for s in specialists.SPECIALISTS)]
    for m in pkgutil.walk_packages(synapse.__path__, "synapse."):  # a subclass only exists once its module is imported
        if not m.name.endswith(".__main__"):  # entry points: they start a server on import
            importlib.import_module(m.name)
    shipped = {c for c in _all_subclasses(SynapseAgent) if c.__module__.startswith("synapse.") and c.__name__ not in ("KnowledgeAgent", "StudioAgent")}  # the shared bases: KnowledgeAgent, and StudioAgent which a studio build subclasses
    assert shipped <= set(found), f"agent classes missing from the registry: {shipped - set(found)}"
    return found


@pytest.mark.parametrize("cls", agent_classes(), ids=lambda c: c.label)
def test_no_caller_field_is_rendered_before_the_marker_in_any_agent(tmp_path, cls):
    h = harness(tmp_path, start=cls, active=cls.label, verified=True, responses=[say("hello", "Hi.")])
    h.run("hello")
    text = system_text(h.llm.requests[-1])
    assert text.count(CALLER_SECTION) == 1
    fixed, caller = text.split(CALLER_SECTION, 1)
    assert any(n in caller for n in NOTES)  # the verification facts are rendered, after the marker
    assert not any(n in fixed for n in NOTES)
    for w in CALLER_WORDS:
        assert w not in fixed
    # and what the static proxy would cache is exactly that fixed part
    cached = [b for b in _cached_system([{"type": "text", "text": text}]) if "cache_control" in b]
    assert [b["text"] for b in cached] == [fixed]


@pytest.mark.parametrize("mode", [True, "static"])
@pytest.mark.parametrize("cls", agent_classes(), ids=lambda c: c.label)
def test_what_reaches_the_api_marks_only_the_fixed_prefix_and_the_last_tool(tmp_path, cls, mode):
    h = harness(tmp_path, start=cls, active=cls.label, verified=True, responses=[say("hello", "Hi.")])
    h.run("hello")
    text = system_text(h.llm.requests[-1])
    sent = []
    msgs = SimpleNamespace(create=lambda **kw: sent.append(kw))
    client = _with_role_settings(SimpleNamespace(messages=msgs), _roles({"caching": mode}).resolve("voice"))
    cc = {"type": "ephemeral"}  # what the livekit plugin's own ephemeral mode would have added
    client.messages.create(system=[{"type": "text", "text": text, "cache_control": cc}], tools=[{"name": "a"}, {"name": "b"}],
                           messages=[{"role": "assistant", "content": [{"type": "text", "text": "x", "cache_control": cc}]},
                                     {"role": "user", "content": [{"type": "text", "text": "card 1111", "cache_control": cc}]}])
    kw = sent[0]
    assert [b["text"] for b in kw["system"] if "cache_control" in b] == [text.split(CALLER_SECTION, 1)[0]]
    assert [t["name"] for t in kw["tools"] if "cache_control" in t] == ["b"]
    assert "cache_control" not in json.dumps(kw["messages"])


def test_a_card_list_is_after_the_marker_for_the_agent_that_has_one(tmp_path):
    h = harness(tmp_path, start=specialists_cls("lost_card"), active="lost_card", verified=True, responses=[say("hello", "Hi.")])
    h.run("hello")
    fixed, caller = system_text(h.llm.requests[-1]).split(CALLER_SECTION, 1)
    assert "card-1: debit card ending 1111" in caller and "1111" not in fixed


def specialists_cls(name):
    m, c = specialists.get(name).agent.split(":")
    return getattr(importlib.import_module(m), c)


def test_caller_text_that_reproduces_the_marker_cannot_move_itself_into_the_cached_part(tmp_path):
    class Evil(FrontDoor):
        async def _facts(self, tier):
            return "x" + CALLER_SECTION + "INJECTED-9999"
    h = harness(tmp_path, start=Evil, active="front_door", verified=True, responses=[say("hello", "Hi.")])
    h.run("hello")
    text = system_text(h.llm.requests[-1])
    assert text.count(CALLER_SECTION) == 2 and "INJECTED-9999" in text.split(CALLER_SECTION)[2]
    cached = [b["text"] for b in _cached_system([{"type": "text", "text": text}]) if "cache_control" in b]
    assert len(cached) == 1 and "INJECTED" not in cached[0] and not any(n in cached[0] for n in NOTES)


def test_split_is_on_the_first_marker_only_and_the_rest_is_uncached():
    out = _cached_system([{"type": "text", "text": "fixed" + CALLER_SECTION + "a" + CALLER_SECTION + "b"}])
    assert out == [{"type": "text", "text": "fixed", "cache_control": {"type": "ephemeral"}},
                   {"type": "text", "text": CALLER_SECTION + "a" + CALLER_SECTION + "b"}]


def test_with_no_marker_the_last_block_is_marked():  # the agent always writes the marker before any caller data
    out = _cached_system([{"type": "text", "text": "one"}, {"type": "text", "text": "two"}])
    assert "cache_control" not in out[0] and out[1]["cache_control"] == {"type": "ephemeral"}


def test_the_caller_half_never_carries_a_cache_control_even_one_the_input_had():
    out = _cached_system([{"type": "text", "text": "fixed" + CALLER_SECTION + "card 1111", "cache_control": {"type": "ephemeral"}}])
    assert out[0]["cache_control"] and "cache_control" not in out[1] and "1111" in out[1]["text"]


def test_a_marker_at_the_start_marks_nothing_and_sends_no_empty_block():
    out = _cached_system([{"type": "text", "text": CALLER_SECTION + "card 1111"}])
    assert out == [{"type": "text", "text": CALLER_SECTION + "card 1111"}]
    assert all(b["text"] for b in out)


def _roles(role):
    cfg = {"default": "c", "providers": {"c": {"kind": "anthropic-login", "model": "claude-haiku-5-5"}}, "roles": {"voice": role}}
    return Providers(ProvidersConfig.model_validate(cfg), env={})


def _proxy_sent(**kw):
    sent = []
    client = _with_role_settings(SimpleNamespace(messages=SimpleNamespace(create=lambda **k: sent.append(k))),
                                 _roles({"caching": "static"}).resolve("voice"))
    client.messages.create(**kw)
    return sent[0]


def test_the_proxy_never_changes_the_callers_own_objects():
    import copy
    cc = {"type": "ephemeral"}
    kw = dict(system=[{"type": "text", "text": "f" + CALLER_SECTION + "c", "cache_control": cc}], tools=[{"name": "a"}, {"name": "b"}],
              messages=[{"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t", "cache_control": cc,
                                                      "content": [{"type": "text", "text": "x", "cache_control": cc}]}]}])
    before = copy.deepcopy(kw)
    _proxy_sent(**kw)
    assert kw == before


def test_cache_control_in_a_tool_results_nested_content_is_stripped():
    cc = {"type": "ephemeral"}
    sent = _proxy_sent(messages=[{"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t",
                                  "content": [{"type": "text", "text": "x", "cache_control": cc}]}]}])
    assert "cache_control" not in json.dumps(sent["messages"])


def test_only_the_one_fixed_block_is_marked_whatever_the_input_carried():
    cc = {"type": "ephemeral"}
    out = _cached_system([{"type": "text", "text": "a", "cache_control": cc}, {"type": "text", "text": "f" + CALLER_SECTION + "c"},
                          {"type": "text", "text": "z", "cache_control": cc}])
    assert [b["text"] for b in out if "cache_control" in b] == ["f"]
    out = _cached_system([{"type": "text", "text": "a", "cache_control": cc}, {"type": "text", "text": "b", "cache_control": cc}])
    assert [b["text"] for b in out if "cache_control" in b] == ["b"]


@pytest.mark.parametrize("cls", [FrontDoor, specialists_cls("lost_card")], ids=lambda c: c.label)
def test_unverified_instructions_have_no_marker_and_hold_no_caller_data(tmp_path, cls):
    # with no marker the proxy caches the whole block, so that block must hold no caller data
    h = harness(tmp_path, start=cls, active=cls.label, verified=False, responses=[say("hello", "Hi.")])
    h.run("hello")
    text = system_text(h.llm.requests[-1])
    assert CALLER_SECTION not in text
    for w in CALLER_WORDS:
        assert w not in text
    assert [b["text"] for b in _cached_system([{"type": "text", "text": text}]) if "cache_control" in b] == [text]


def test_a_handoff_note_with_caller_facts_stays_out_of_the_system_block():
    from livekit.agents import llm
    ctx = llm.ChatContext.empty()
    ctx.add_message(role="system", content="base prompt", id="lk.agent_task.instructions")
    ctx.add_message(role="system", content="Handoff: caller C1001, card ending 1111")
    ctx.add_message(role="user", content="hi")
    assert system_text(ctx) == "base prompt"


def _anthropic_entry(caps):
    cfg = {"default": "c", "providers": {"c": {"kind": "anthropic-login", "model": "claude-haiku-5-5", "capabilities": caps}}, "roles": {"voice": {}}}
    return Providers(ProvidersConfig.model_validate(cfg), env={}).resolve("voice")


@pytest.mark.parametrize("caching", ["none", "automatic"])
@pytest.mark.parametrize("on", [True, "static"])
def test_no_cache_control_for_an_entry_that_is_not_ephemeral(caching, on):
    sent = []
    client = _with_role_settings(SimpleNamespace(messages=SimpleNamespace(create=lambda **k: sent.append(k))),
                                 _anthropic_entry({"caching": caching}), on)  # an explicit caching skips the startup check
    client.messages.create(system="f" + CALLER_SECTION + "c", tools=[{"name": "a"}], messages=[])
    assert "cache_control" not in json.dumps(sent[0])
    assert sent[0]["system"] == "f" + CALLER_SECTION + "c"


def test_cache_control_is_sent_for_an_ephemeral_entry():
    sent = []
    client = _with_role_settings(SimpleNamespace(messages=SimpleNamespace(create=lambda **k: sent.append(k))), _anthropic_entry({}), True)
    client.messages.create(system="f", tools=[{"name": "a"}], messages=[])
    assert "cache_control" in json.dumps(sent[0])
