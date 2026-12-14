"""caching = "history": one more cache breakpoint, on the last block of the last assistant message, so each request
reads the conversation so far from the cache instead of paying for all of it again."""
import copy
import json
from types import SimpleNamespace

import pytest
from fake_llm import call, say
from livekit.agents import llm
from session_harness import harness

from synapse.providers.config import ProvidersConfig
from synapse.providers.factory import _with_role_settings
from synapse.providers.registry import Providers

CC = {"type": "ephemeral"}


def _registry(caching, caps=None, role="voice"):
    cfg = {"default": "c", "providers": {"c": {"kind": "anthropic-login", "model": "claude-haiku-5-5", "capabilities": caps or {}}},
           "roles": {role: {"caching": caching}}}
    return Providers(ProvidersConfig.model_validate(cfg), env={})


def _resolved(caching, caps=None):
    return _registry(caching, caps).resolve("voice")


def sent(caching="history", caps=None, **kw):
    out = []
    client = _with_role_settings(SimpleNamespace(messages=SimpleNamespace(create=lambda **k: out.append(k))), _resolved(caching, caps))
    client.messages.create(**kw)
    return out[0]


def marked(messages) -> list[tuple[int, int]]:
    return [(i, j) for i, m in enumerate(messages) if isinstance(m["content"], list)
            for j, b in enumerate(m["content"]) if "cache_control" in b]


def anthropic(ctx) -> dict:
    """What the livekit plugin sends for this context (llm.py: to_provider_format, every Claude model ends on a user turn)."""
    messages, extra = ctx.to_provider_format(format="anthropic", inject_trailing_user_message=True)
    return {"system": [{"type": "text", "text": t} for t in extra.system_messages], "messages": messages}


def test_the_last_block_of_the_last_assistant_message_is_the_one_marked():
    msgs = [{"role": "user", "content": [{"type": "text", "text": "hi", "cache_control": CC}]},
            {"role": "assistant", "content": [{"type": "text", "text": "a"}, {"type": "tool_use", "id": "t", "name": "x", "input": {}}]},
            {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t", "content": "r"}]}]
    out = sent(system="s", tools=[{"name": "a"}], messages=msgs)
    assert marked(out["messages"]) == [(1, 1)]
    assert out["system"][-1]["cache_control"] == CC and out["tools"][-1]["cache_control"] == CC


def test_string_content_is_marked_as_one_text_block_and_nothing_before_an_assistant_line():
    out = sent(messages=[{"role": "user", "content": "hi"}, {"role": "assistant", "content": "hello"}, {"role": "user", "content": "x"}])
    assert out["messages"][1]["content"] == [{"type": "text", "text": "hello", "cache_control": CC}]
    assert marked(sent(messages=[{"role": "user", "content": [{"type": "text", "text": "hi"}]}])["messages"]) == []


def test_the_callers_objects_are_never_changed():
    kw = {"messages": [{"role": "assistant", "content": [{"type": "text", "text": "a"}]}, {"role": "user", "content": "b"}]}
    before = copy.deepcopy(kw)
    sent(**kw)
    assert kw == before


@pytest.mark.parametrize("caching", ["static"])
def test_static_caching_still_marks_no_message(caching):
    out = sent(caching, messages=[{"role": "assistant", "content": [{"type": "text", "text": "a"}]}, {"role": "user", "content": "b"}])
    assert "cache_control" not in json.dumps(out["messages"])


@pytest.mark.parametrize("caps", [{"caching": "none"}, {"caching": "automatic"}])
def test_no_mark_for_an_entry_that_is_not_ephemeral(caps):
    r = _resolved("static", caps)
    out = []
    client = _with_role_settings(SimpleNamespace(messages=SimpleNamespace(create=lambda **k: out.append(k))), r, "history")
    client.messages.create(messages=[{"role": "assistant", "content": "a"}, {"role": "user", "content": "b"}])
    assert "cache_control" not in json.dumps(out[0])


def _unmarked(messages) -> list:
    return [{**m, "content": [{k: v for k, v in b.items() if k != "cache_control"} for b in m["content"]]} for m in messages]


def _prefix_holds(earlier: dict, later: dict) -> None:
    """What `earlier` cached (up to its marked block) is sent unchanged at the start of `later`: the cache is read."""
    e, l = sent(**earlier), sent(**later)
    ((i, j),) = marked(e["messages"])
    em, lm = _unmarked(e["messages"]), _unmarked(l["messages"])
    assert lm[:i] == em[:i] and lm[i]["content"][:j + 1] == em[i]["content"][:j + 1] and lm[i]["role"] == em[i]["role"]
    assert e["system"] == l["system"]


def _requests(tmp_path):
    h = harness(tmp_path, responses=[say("hello", "Hi, how can I help?"), call("am i verified", "check_verification"),
                                     say("unverified", "Please use the keypad."), say("thanks", "You're welcome."),
                                     say("one more", "Sure.")])
    for line in ("hello", "am i verified", "thanks", "one more"):
        h.run(line)
    return h.llm.requests


def test_every_request_of_a_call_reads_what_the_one_before_it_cached(tmp_path):
    reqs = [anthropic(r) for r in _requests(tmp_path)]
    assert len(reqs) >= 5
    for earlier, later in zip(reqs[1:], reqs[2:]):
        _prefix_holds(earlier, later)


def test_a_verified_callers_section_is_the_same_on_every_request_so_the_history_stays_cached(tmp_path):
    from session_harness import LostCard
    h = harness(tmp_path, start=LostCard, active="lost_card", verified=True,
                responses=[say("hello", "Hi."), say("my card", "Which card?"), say("the debit one", "Got it.")])
    for line in ("hello", "my card", "the debit one"):
        h.run(line)
    reqs = [anthropic(r) for r in h.llm.requests]
    assert len(reqs) == 3 and "About this caller" in reqs[0]["system"][0]["text"]
    for earlier, later in zip(reqs[1:], reqs[2:]):
        _prefix_holds(earlier, later)


def test_a_coach_note_for_one_request_and_a_stubbed_search_result_keep_the_prefix(tmp_path):
    reqs = _requests(tmp_path)
    coached = reqs[-2].copy()
    coached.items.append(llm.ChatMessage(role="system", content=["coach: be brief"], extra={"coach": 1}))
    _prefix_holds(anthropic(coached), anthropic(reqs[-1]))
    stubbed = reqs[-1].copy()
    for i, item in enumerate(stubbed.items):
        if item.type == "function_call_output":
            stubbed.items[i] = item.model_copy(update={"output": "(earlier search, not shown)"})
    tool_round = next(r for r in reqs if r.items[-1].type == "function_call_output")
    _prefix_holds(anthropic(tool_round), anthropic(stubbed))


def test_the_old_boolean_caching_is_refused():
    from pydantic import ValidationError
    from synapse.providers.config import RoleBinding
    for old in (True, False):
        with pytest.raises(ValidationError):
            RoleBinding(caching=old)


@pytest.mark.parametrize("caching,caps,shown", [("static", {}, "caching static"), ("history", {}, "caching history"), ("turns", {}, "caching turns"),
                                                ("history", {"caching": "none"}, "caching none"), ("static", {"caching": "automatic"}, "caching none")])
def test_status_shows_the_caching_that_takes_effect(caching, caps, shown):
    cfg = {"default": "c", "providers": {"c": {"kind": "openai-compatible", "model": "m", "base_url": "http://127.0.0.1:9/v1",
                                                "capabilities": {"streaming": True, "tools": True, "forced_tool": True, "usage": "exact", "caching": "ephemeral", **caps}}},
           "roles": {"voice": {"caching": caching}}}
    row = next(r for r in Providers(ProvidersConfig.model_validate(cfg), env={}).public_status() if r["role"] == "voice")
    assert shown in row["settings"]


def test_turns_marks_the_newest_admin_message_and_the_tail():
    msgs = [{"role": "user", "content": "a"}, {"role": "assistant", "content": [{"type": "text", "text": "s"}]},
            {"role": "user", "content": "b"}, {"role": "assistant", "content": [{"type": "tool_use", "id": "t", "name": "x", "input": {}}]},
            {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t", "content": "r"}, {"type": "text", "text": "note"}]}]
    before = copy.deepcopy(msgs)
    out = sent("turns", system="s", tools=[{"name": "a"}], messages=msgs)
    assert marked(out["messages"]) == [(2, 0), (4, 1)]
    assert out["messages"][2]["content"] == [{"type": "text", "text": "b", "cache_control": CC}] and msgs == before


def test_turns_strips_the_marks_a_caller_set_and_marks_one_block_once():
    msgs = [{"role": "user", "content": [{"type": "text", "text": "a", "cache_control": CC}, {"type": "text", "text": "b", "cache_control": CC}]},
            {"role": "assistant", "content": [{"type": "text", "text": "s", "cache_control": CC}]}, {"role": "user", "content": "c"}]
    assert marked(sent("turns", messages=msgs)["messages"]) == [(2, 0)]


def test_only_the_builder_may_use_turns():
    r = _registry("turns")
    assert r.resolved_problem("voice", r.resolve("voice")) == 'role voice: caching = "turns" is for the builder role only: it would put the caller\'s newest line in the provider cache'
    for role in ("observer", "summariser"):
        r = _registry("turns", role=role)
        assert "builder role only" in r.resolved_problem(role, r.resolve(role)), role
    r = _registry("turns", role="voice.front_door")
    assert "newest line" in r.resolved_problem("voice.front_door", r.resolve("voice.front_door"))
    r = _registry("history")
    assert r.resolved_problem("voice", r.resolve("voice")) is None


def test_turns_is_refused_without_ephemeral_caching():
    r = _registry("turns", {"caching": "none"}, role="builder")
    assert "does not support caching = \"turns\"" in r.resolved_problem("builder", r.resolve("builder"))
    r = _registry("turns", role="builder")
    assert r.resolved_problem("builder", r.resolve("builder")) is None


def test_turns_strips_every_mark_the_caller_set_and_sends_exactly_four():
    cc = {"cache_control": CC}
    kw = {"tools": [{"name": "a", **cc}, {"name": "b", **cc}, {"name": "c"}], "system": [{"type": "text", "text": "x", **cc}, {"type": "text", "text": "y", **cc}],
          "messages": [{"role": "user", "content": [{"type": "text", "text": "a", **cc}]}, {"role": "assistant", "content": [{"type": "text", "text": "b", **cc}]},
                       {"role": "user", "content": [{"type": "text", "text": "c", **cc}, {"type": "text", "text": "d", **cc}]}]}
    out = sent("turns", **kw)
    assert [i for i, t in enumerate(out["tools"]) if "cache_control" in t] == [2]
    assert [i for i, b in enumerate(out["system"]) if "cache_control" in b] == [1]
    assert marked(out["messages"]) == [(2, 1)]  # one block: the newest admin message is also the last message
    assert json.dumps(out).count("cache_control") == 3


def test_a_retried_call_sends_the_same_marks_through_the_turns_proxy():
    out = []
    client = _with_role_settings(SimpleNamespace(messages=SimpleNamespace(create=lambda **k: out.append(k))), _registry("turns", role="builder").resolve("builder"))
    msgs = [{"role": "user", "content": "ask"}, {"role": "assistant", "content": [{"type": "tool_use", "id": "t", "name": "x", "input": {}}]},
            {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t", "content": "r"}]}]
    before = copy.deepcopy(msgs)
    for _ in range(2):
        client.messages.create(system="s", tools=[{"name": "a"}], messages=msgs)
    assert out[0] == out[1] and marked(out[0]["messages"]) == [(0, 0), (2, 0)] and msgs == before
