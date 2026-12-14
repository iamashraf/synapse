import asyncio
import json
import logging
import os
import time
from dataclasses import replace
from types import SimpleNamespace

import anthropic
import pytest

from fake_claude import FakeSDK, text_reply
from fake_openai_server import BadJson, FakeOpenAI, Hang, NoUsage, Status, Text, ToolCall
from synapse.evals.client import MODEL, ClaudeClient
from synapse.evals.judge import JudgeError, Verdict, ask_judge
from synapse.providers.adapters import AsyncOpenAICompatSDK, Block, OpenAICompatSDK, from_openai_reply, to_openai_request
from synapse.providers.config import ProvidersConfig, load_config
from synapse.providers.errors import ModelRejected, ModelUnavailable
from synapse.providers.factory import make_async_sdk, make_client, make_sdk
from synapse.providers.registry import Providers
from synapse.providers.secrets import Redacted

VERDICT = {"name": "record_verdict", "description": "Record.", "input_schema": Verdict.model_json_schema()}
HELLO = [{"role": "user", "content": "hi"}]


def entry(url, kind="openai-compatible", **extra):
    e = {"kind": kind, "model": "fake-model", "base_url": url, **extra}
    if kind == "openai":
        e["secret_file"] = "/unused"
    return e


def resolved(url, kind="openai-compatible", role="summariser", **over):
    cfg = ProvidersConfig.model_validate({"default": "e", "providers": {"e": entry(url, kind)}})
    return replace(Providers(cfg, env={}).resolve(role), **over)


def sdk_for(srv, **over):
    return OpenAICompatSDK(resolved(srv.base_url, **{"retries": 0, "timeout_s": 5.0, **over}))


def test_text_reply_translates_to_anthropic_blocks():
    with FakeOpenAI([Text("hello", 12, 3)]) as srv:
        r = sdk_for(srv).messages.create(model="fake-model", max_tokens=50, messages=HELLO)
    assert r.content == [Block("text", text="hello")] and r.stop_reason == "end_turn"
    assert (r.usage.input_tokens, r.usage.output_tokens, r.usage.estimated) == (12, 3, False)


def test_tool_use_reply_translates_name_and_input():
    with FakeOpenAI([ToolCall("record_verdict", '{"verdict":"pass","reason":"x"}')]) as srv:
        r = sdk_for(srv).messages.create(max_tokens=50, messages=HELLO, tools=[VERDICT])
    assert r.content == [Block("tool_use", id="call_1", name="record_verdict", input={"verdict": "pass", "reason": "x"})]
    assert r.stop_reason == "tool_use"


def test_forced_tool_choice_goes_as_named_function():
    with FakeOpenAI() as srv:
        sdk_for(srv).messages.create(max_tokens=50, messages=HELLO, tools=[VERDICT],
                                     tool_choice={"type": "tool", "name": "record_verdict"})
    assert srv.requests[0]["tool_choice"] == {"type": "function", "function": {"name": "record_verdict"}}


def test_tool_choice_any_and_auto():
    r = resolved("http://127.0.0.1:1/v1")
    base = {"messages": HELLO, "tools": [VERDICT]}
    assert to_openai_request({**base, "tool_choice": {"type": "any"}}, r)["tool_choice"] == "required"
    assert to_openai_request({**base, "tool_choice": {"type": "auto"}}, r)["tool_choice"] == "auto"
    assert "tool_choice" not in to_openai_request({"messages": HELLO, "tool_choice": {"type": "auto"}}, r)


def test_tool_input_schema_becomes_parameters_without_strict():
    with FakeOpenAI() as srv:
        sdk_for(srv).messages.create(max_tokens=50, messages=HELLO, tools=[VERDICT])
    (tool,) = srv.requests[0]["tools"]
    assert tool == {"type": "function", "function": {"name": "record_verdict", "description": "Record.",
                                                     "parameters": Verdict.model_json_schema()}}
    assert "strict" not in json.dumps(tool)
    with FakeOpenAI() as srv:  # an Anthropic strict tool (the builder's say) reaches a local entry without the flag
        sdk_for(srv).messages.create(max_tokens=50, messages=HELLO, tools=[{**VERDICT, "strict": True}])
    assert "strict" not in json.dumps(srv.requests[0]["tools"])


def test_tool_result_blocks_become_tool_messages():
    history = [
        {"role": "user", "content": "freeze it"},
        {"role": "assistant", "content": [{"type": "text", "text": "One moment."},
                                          {"type": "tool_use", "id": "t1", "name": "freeze", "input": {"card": "a"}}]},
        {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t1", "content": "done"},
                                     {"type": "text", "text": "thanks"}]},
    ]
    with FakeOpenAI() as srv:
        sdk_for(srv).messages.create(max_tokens=50, system="rules", messages=history)
    assert srv.requests[0]["messages"] == [
        {"role": "system", "content": "rules"},
        {"role": "user", "content": "freeze it"},
        {"role": "assistant", "content": "One moment.",
         "tool_calls": [{"id": "t1", "type": "function", "function": {"name": "freeze", "arguments": '{"card": "a"}'}}]},
        {"role": "tool", "tool_call_id": "t1", "content": "done"},
        {"role": "user", "content": "thanks"}]


def test_system_becomes_one_system_message_first():
    with FakeOpenAI() as srv:
        sdk_for(srv).messages.create(max_tokens=5, system=[{"type": "text", "text": "a", "cache_control": {"type": "ephemeral"}},
                                                           {"type": "text", "text": "b"}], messages=HELLO)
    msgs = srv.requests[0]["messages"]
    assert msgs[0] == {"role": "system", "content": "ab"} and [m["role"] for m in msgs].count("system") == 1


def test_max_tokens_param_by_kind():
    with FakeOpenAI() as srv:
        OpenAICompatSDK(resolved(srv.base_url, retries=0)).messages.create(max_tokens=7, messages=HELLO)
        OpenAICompatSDK(resolved(srv.base_url, "openai", retries=0), Redacted("k")).messages.create(max_tokens=8, messages=HELLO)
    assert srv.requests[0]["max_tokens"] == 7 and "max_completion_tokens" not in srv.requests[0]
    assert srv.requests[1]["max_completion_tokens"] == 8 and "max_tokens" not in srv.requests[1]


def test_thinking_and_cache_control_are_dropped_and_an_unknown_option_is_refused():
    r = resolved("http://127.0.0.1:1/v1")
    req = to_openai_request({"messages": HELLO, "thinking": {"type": "disabled"}, "metadata": {"u": 1},
                             "cache_control": {"type": "ephemeral"}, "temperature": 0.2}, r)
    assert set(req) == {"model", "messages", "temperature"} and req["model"] == "fake-model"
    with pytest.raises(ValueError, match="frobnicate"):
        to_openai_request({"messages": HELLO, "frobnicate": 1}, r)


def test_invalid_tool_json_gives_input_none_and_judge_raises_judge_error():
    with FakeOpenAI([BadJson()]) as srv:
        sdk = sdk_for(srv)
        assert sdk.messages.create(max_tokens=50, messages=HELLO, tools=[VERDICT]).content[0].input is None
        srv.script.append(BadJson())
        with pytest.raises(JudgeError):
            ask_judge(ClaudeClient(100_000, sdk=sdk), "x", "record_verdict", Verdict, "p")


def test_finish_reason_mapping():
    with FakeOpenAI([Text("a", finish_reason="length"), Text("b", finish_reason="content_filter"), Text("c")]) as srv:
        sdk = sdk_for(srv)
        reasons = [sdk.messages.create(max_tokens=5, messages=HELLO).stop_reason for _ in range(3)]
    assert reasons == ["max_tokens", "refusal", "end_turn"]


def test_missing_usage_is_flagged_estimated_and_count_tokens_raises():
    with FakeOpenAI([NoUsage(Text("x")), NoUsage(Text("x"))]) as srv:
        sdk = sdk_for(srv)
        r = sdk.messages.create(max_tokens=5, messages=HELLO)
        assert r.usage.estimated and r.usage.input_tokens == 0
        with pytest.raises(ModelRejected, match="no usage"):
            sdk.messages.count_tokens(system="s", tools=[], messages=HELLO)


def test_count_tokens_is_one_small_request_returning_prompt_tokens():
    with FakeOpenAI([Text("ok", 321, 1)]) as srv:
        n = sdk_for(srv).messages.count_tokens(system="sys", tools=[VERDICT], messages=HELLO).input_tokens
    assert n == 321 and srv.requests[0]["max_tokens"] == 16 and len(srv.requests) == 1
    assert srv.requests[0]["messages"][0] == {"role": "system", "content": "sys"}


@pytest.mark.parametrize("script,exc", [(Status(500), ModelUnavailable), (Status(429), ModelUnavailable),
                                        (Status(401), ModelRejected), (Status(404), ModelRejected)])
def test_error_mapping(script, exc):
    with FakeOpenAI([script]) as srv:
        with pytest.raises(exc) as e:
            sdk_for(srv).messages.create(max_tokens=5, messages=HELLO)
    if exc is ModelRejected:
        assert e.value.status_code == script.code


def test_connection_refused_is_unavailable():
    with pytest.raises(ModelUnavailable):
        OpenAICompatSDK(resolved("http://127.0.0.1:9/v1", retries=0, timeout_s=2.0)).messages.create(max_tokens=5, messages=HELLO)


def test_timeout_when_server_hangs_is_unavailable_within_the_entry_timeout(clock_bound):
    with FakeOpenAI([Hang()]) as srv:
        start = time.monotonic()
        with pytest.raises(ModelUnavailable):
            sdk_for(srv, timeout_s=0.5).messages.create(max_tokens=5, messages=HELLO)
    assert not clock_bound or time.monotonic() - start < 2.0


def test_retries_are_bounded_and_counted():
    with FakeOpenAI([Status(503)] * 3) as srv:
        with pytest.raises(ModelUnavailable):
            sdk_for(srv, retries=2).messages.create(max_tokens=5, messages=HELLO)
        assert len(srv.requests) == 3


def test_error_message_is_the_class_name_only():
    with FakeOpenAI([Status(500)]) as srv:
        with pytest.raises(ModelUnavailable) as e:
            sdk_for(srv).messages.create(max_tokens=5, messages=HELLO)
    assert "SENTINEL" not in str(e.value) and "SENTINEL" not in repr(e.value) and e.value.__cause__ is None
    assert str(e.value) == "InternalServerError"
    assert e.value.__context__ is None


def test_authorization_header_carries_the_key_and_nothing_else_does(caplog):
    caplog.set_level(logging.DEBUG)
    for name in ("openai", "httpx2"):
        caplog.set_level(logging.DEBUG, logger=name)
    with FakeOpenAI() as srv:
        r = resolved(srv.base_url, "openai", retries=0)
        OpenAICompatSDK(r, Redacted("sk-SENTINEL")).messages.create(max_tokens=5, system="s", messages=HELLO, tools=[VERDICT])
        sent = srv.requests[0]
    assert sent.authorization == "Bearer sk-SENTINEL"
    assert "SENTINEL" not in json.dumps(sent) and "SENTINEL" not in caplog.text
    assert {rec.name.split(".")[0] for rec in caplog.records} & {"openai", "httpx2"}


def test_no_key_entry_sends_the_placeholder_not_the_environment_key(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-SENTINEL")
    with FakeOpenAI() as srv:
        sdk_for(srv).messages.create(max_tokens=5, messages=HELLO)
    assert srv.requests[0].authorization == "Bearer local"


def test_openai_base_url_in_the_environment_is_not_followed(monkeypatch):
    monkeypatch.setenv("OPENAI_BASE_URL", "http://127.0.0.1:9/v1")
    with FakeOpenAI() as srv:
        sdk_for(srv).messages.create(max_tokens=5, messages=HELLO)
        assert len(srv.requests) == 1


def test_async_adapter_matches_sync():
    async def go(url):
        sdk = AsyncOpenAICompatSDK(resolved(url, retries=0))
        try:
            return await sdk.messages.create(max_tokens=50, messages=HELLO, tools=[VERDICT])
        finally:
            await sdk.close()
    with FakeOpenAI([ToolCall("record_verdict", '{"verdict":"pass","reason":"x"}', 5, 2)] * 2) as srv:
        sync = sdk_for(srv).messages.create(max_tokens=50, messages=HELLO, tools=[VERDICT])
        assert asyncio.run(go(srv.base_url)) == sync


def test_async_adapter_maps_errors():
    async def go(url):
        sdk = AsyncOpenAICompatSDK(resolved(url, retries=0))
        try:
            await sdk.messages.create(max_tokens=50, messages=HELLO)
        finally:
            await sdk.close()
    with FakeOpenAI([Status(500)]) as srv, pytest.raises(ModelUnavailable):
        asyncio.run(go(srv.base_url))


def test_budgeted_client_counts_openai_usage(tmp_path):
    with FakeOpenAI([Text("a b c", 40, 3)]) as srv:
        key = tmp_path / "k"
        key.write_text("k")
        key.chmod(0o600)
        reg = Providers(ProvidersConfig.model_validate({
            "default": "e", "providers": {"e": {**entry(srv.base_url, "openai"), "secret_file": str(key)}},
            "roles": {"eval.judge": {"retries": 0}}}), env={})
        c = make_client("eval.judge", budget_tokens=1000, registry=reg)
        c.create("case", max_tokens=50, messages=HELLO)
        assert c.used == 43 and c.count_method == "probe" and c.model == "fake-model"
        assert srv.requests[0]["model"] == "fake-model"


def test_bound_sdk_ignores_a_model_the_caller_passes():
    reg = Providers(load_config(), env={})
    with FakeOpenAI() as srv:
        reg = Providers(ProvidersConfig.model_validate({"default": "e", "providers": {"e": entry(srv.base_url)}}), env={})
        make_sdk("simcaller", registry=reg).messages.create(model="not-this-one", max_tokens=5, messages=HELLO)
    assert srv.requests[0]["model"] == "fake-model"


def no_http(kw):
    """The factory adds one argument, an http_client that blanks error bodies; it is checked once here and left out of the rest."""
    assert type(kw["http_client"]).__name__.endswith("HttpxClient")
    return {k: v for k, v in kw.items() if k != "http_client"}


def test_anthropic_login_factory_passes_no_key_and_only_the_role_numbers(monkeypatch):
    seen = {}
    monkeypatch.setattr(anthropic, "AsyncAnthropic", lambda **kw: (seen.setdefault("async", no_http(kw)), SimpleNamespace(messages=object()))[1])
    monkeypatch.setattr(anthropic, "Anthropic", lambda **kw: (seen.setdefault("sync", no_http(kw)), SimpleNamespace(messages=object()))[1])
    reg = Providers(load_config(), env={})
    make_async_sdk("summariser", registry=reg)
    make_sdk("eval.judge", registry=reg)
    assert seen == {"async": {"timeout": 3.5, "max_retries": 1}, "sync": {"timeout": 30.0, "max_retries": 2}}
    seen.clear()
    make_sdk("voice", registry=reg)
    assert seen == {"sync": {}}


def test_anthropic_key_factory_passes_the_key_from_the_file(monkeypatch, tmp_path):
    seen = {}
    monkeypatch.setattr(anthropic, "Anthropic", lambda **kw: seen.update(no_http(kw)) or SimpleNamespace(messages=object()))
    key = tmp_path / "k"
    key.write_text("sk-SENTINEL\n")
    key.chmod(0o600)
    cfg = ProvidersConfig.model_validate({"default": "k", "providers": {
        "k": {"kind": "anthropic-key", "model": "claude-haiku-5-5", "secret_file": str(key)}}})
    sdk = make_sdk("eval.judge", registry=Providers(cfg, env={}))
    assert seen == {"api_key": "sk-SENTINEL", "base_url": "https://api.anthropic.com", "timeout": 30.0, "max_retries": 2}
    assert "SENTINEL" not in repr(sdk.resolved) and sdk.count_method == "api"


def test_existing_fake_claude_still_drives_the_client():
    sdk = FakeSDK([text_reply("hi")])
    ClaudeClient(1000, sdk=sdk).create("x", max_tokens=5, messages=[])
    assert sdk.calls[0]["model"] == MODEL and ClaudeClient(1000, sdk=sdk).count_method == "api"


def test_no_environment_leaks_into_the_default_client(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-SENTINEL")
    seen = {}
    monkeypatch.setattr(anthropic, "Anthropic", lambda **kw: seen.update(no_http(kw)) or SimpleNamespace(messages=object()))
    make_sdk("eval.judge", registry=Providers(load_config(), env=os.environ))
    assert "api_key" not in seen


def test_an_openai_reply_with_cached_tokens_counts_them_once():
    details = SimpleNamespace(cached_tokens=800)
    resp = SimpleNamespace(choices=[], usage=SimpleNamespace(prompt_tokens=1000, completion_tokens=10, prompt_tokens_details=details))
    u = from_openai_reply(resp).usage
    assert (u.input_tokens, u.cache_read_input_tokens) == (200, 800)
