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


def _resolved(caching, caps=None):
    cfg = {"default": "c", "providers": {"c": {"kind": "anthropic-login", "model": "claude-haiku-5-5", "capabilities": caps or {}}},
           "roles": {"voice": {"caching": caching}}}
    return Providers(ProvidersConfig.model_validate(cfg), env={}).resolve("voice")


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
    assert out["system"][-1]["cache_control"] == CC and out["tools"][-1]["cache_control"] == CC  # 3 breakpoints of the 4 allowed


def test_string_content_is_marked_as_one_text_block_and_nothing_before_an_assistant_line():
    out = sent(messages=[{"role": "user", "content": "hi"}, {"role": "assistant", "content": "hello"}, {"role": "user", "content": "x"}])
    assert out["messages"][1]["content"] == [{"type": "text", "text": "hello", "cache_control": CC}]
    assert marked(sent(messages=[{"role": "user", "content": [{"type": "text", "text": "hi"}]}])["messages"]) == []


def test_the_callers_objects_are_never_changed():
    kw = {"messages": [{"role": "assistant", "content": [{"type": "text", "text": "a"}]}, {"role": "user", "content": "b"}]}
    before = copy.deepcopy(kw)
    sent(**kw)
    assert kw == before


@pytest.mark.parametrize("caching", [True, "static"])
def test_static_caching_still_marks_no_message(caching):
    out = sent(caching, messages=[{"role": "assistant", "content": [{"type": "text", "text": "a"}]}, {"role": "user", "content": "b"}])
    assert "cache_control" not in json.dumps(out["messages"])


@pytest.mark.parametrize("caps", [{"caching": "none"}, {"caching": "automatic"}])
def test_no_mark_for_an_entry_that_is_not_ephemeral(caps):
    r = _resolved(False, caps)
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
    assert len(reqs) >= 5  # the tool round is its own request
    for earlier, later in zip(reqs[1:], reqs[2:]):  # the first request has no assistant line yet
        _prefix_holds(earlier, later)


def test_a_verified_callers_section_is_the_same_on_every_request_so_the_history_stays_cached(tmp_path):
    # with history caching the caller section (tier, cards) sits before the cached messages: it must not change per request
    from test_caller_section import specialists_cls
    h = harness(tmp_path, start=specialists_cls("lost_card"), active="lost_card", verified=True,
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
    coached.items.append(llm.ChatMessage(role="system", content=["coach: be brief"], extra={"coach": 1}))  # base.coach_note
    _prefix_holds(anthropic(coached), anthropic(reqs[-1]))
    stubbed = reqs[-1].copy()  # knowledge.py: an earlier search's output is replaced before each new reply
    for i, item in enumerate(stubbed.items):
        if item.type == "function_call_output":
            stubbed.items[i] = item.model_copy(update={"output": "(earlier search, not shown)"})
    tool_round = next(r for r in reqs if r.items[-1].type == "function_call_output")
    _prefix_holds(anthropic(tool_round), anthropic(stubbed))
