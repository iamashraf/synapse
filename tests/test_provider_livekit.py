"""The LiveKit LLM the worker gets from the registry: the default is today's literal call, others go through the same
factory, and the fallback never replays a turn the caller may have heard."""
import asyncio
import json
import logging
import types

import anthropic
import httpx2
import pytest
from livekit.agents import llm
from livekit.agents import APIError
from livekit.agents.types import APIConnectOptions
from livekit.plugins import anthropic as lk_anthropic
from livekit.plugins import openai as lk_openai

from fake_openai_server import FakeOpenAI, SlowStream, Status, Text, ToolCall
from synapse.providers.config import ProvidersConfig, load_config
from synapse.providers.factory import make_livekit_llm
from synapse.providers.registry import Providers

CAPS = {"streaming": True, "tools": True, "forced_tool": True, "usage": "exact"}
ONE_TRY = APIConnectOptions(max_retry=0, retry_interval=0.1, timeout=5.0)


def compat(url, **extra):
    return {"kind": "openai-compatible", "model": "fake-model", "base_url": url, "capabilities": CAPS, **extra}


def providers(entries, roles=None, default=None):
    cfg = {"default": default or next(iter(entries)), "providers": entries, "roles": roles or {}}
    return Providers(ProvidersConfig.model_validate(cfg), env={})


def ctx(text="hi"):
    c = llm.ChatContext.empty()
    c.add_message(role="user", content=text)
    return c


async def drain(stream) -> str:
    out = ""
    async with stream:
        async for chunk in stream:
            out += (chunk.delta.content or "") if chunk.delta else ""
    return out


def no_http(kw):
    """The factory adds one argument, an http_client that blanks error bodies; it is checked once here and left out of the rest."""
    assert type(kw["http_client"]).__name__.endswith("HttpxClient")
    return {k: v for k, v in kw.items() if k != "http_client"}


def capture(monkeypatch):
    seen = {"llm": [], "client": []}
    monkeypatch.setattr(lk_anthropic, "LLM", lambda **kw: seen["llm"].append(kw) or "LLM")
    monkeypatch.setattr(anthropic, "AsyncAnthropic", lambda **kw: seen["client"].append(no_http(kw)) or "CLIENT")
    return seen


def test_default_voice_llm_kwargs_equal_todays_literal(monkeypatch):
    seen = capture(monkeypatch)
    client = types.SimpleNamespace(messages=object())
    monkeypatch.setattr(anthropic, "AsyncAnthropic", lambda **kw: seen["client"].append(no_http(kw)) or client)
    out = make_livekit_llm("voice", agent="front_door", registry=Providers(load_config(), env={}))
    assert out == "LLM"
    assert seen["client"] == [{"max_retries": 0}]  # no key argument: the login profile is used
    assert seen["llm"] == [{"model": "claude-haiku-5-5", "max_tokens": 1024, "client": client,
                            "api_key": "unused-profile-auth"}]
    assert type(client.messages).__name__ == "_RequestDefaults"  # the shipped providers file turns static caching on for voice


def test_caching_only_for_anthropic_kinds(monkeypatch):
    seen = capture(monkeypatch)
    monkeypatch.setattr(anthropic, "AsyncAnthropic", lambda **kw: types.SimpleNamespace(messages=object()))
    reg = Providers(load_config(), env={})
    make_livekit_llm("voice", registry=reg, caching=True)
    assert "caching" not in seen["llm"][0]  # the plugin's own ephemeral mode would mark messages; the proxy does the marking
    seen2 = []
    monkeypatch.setattr(lk_openai, "LLM", lambda **kw: seen2.append(kw) or "LLM")
    make_livekit_llm("voice", registry=providers({"o": compat("http://127.0.0.1:9/v1")}), caching=True)
    assert "caching" not in seen2[0]


def test_anthropic_key_entry_passes_the_key_from_the_file(monkeypatch, tmp_path):
    seen = capture(monkeypatch)
    f = tmp_path / "k"
    f.write_text("SENTINEL-KEY")
    f.chmod(0o600)
    reg = providers({"k": {"kind": "anthropic-key", "model": "claude-haiku-5-5", "secret_file": str(f)}})
    make_livekit_llm("voice", registry=reg)
    assert seen["client"] == [{"api_key": "SENTINEL-KEY", "max_retries": 0, "base_url": "https://api.anthropic.com"}]
    assert seen["llm"][0]["api_key"] == "SENTINEL-KEY"


def test_role_numbers_reach_the_anthropic_client(monkeypatch):
    seen = capture(monkeypatch)
    reg = providers({"c": {"kind": "anthropic-login", "model": "claude-haiku-5-5"}},
                    roles={"voice": {"timeout_s": 4.0, "retries": 1}})
    make_livekit_llm("voice", registry=reg)
    assert seen["client"] == [{"timeout": 4.0, "max_retries": 1}]


def test_openai_compat_llm_has_base_url_timeout_and_no_with_ollama(monkeypatch):
    seen = []
    monkeypatch.setattr(lk_openai, "LLM", lambda **kw: seen.append(kw) or "LLM")
    monkeypatch.setattr(lk_openai.LLM, "with_ollama", None, raising=False)
    make_livekit_llm("voice", registry=providers({"o": compat("http://127.0.0.1:9/v1", timeout_s=7.0, connect_timeout_s=1.5)}))
    kw = seen[0]
    assert kw["base_url"] == "http://127.0.0.1:9/v1" and kw["model"] == "fake-model" and kw["api_key"] == "local"
    assert kw["timeout"] == httpx2.Timeout(7.0, connect=1.5) and kw["max_retries"] == 0
    assert kw["_strict_tool_schema"] is False and kw["prompt_cache_breakpoints"] is False


def test_streaming_turn_returns_text_and_usage():
    async def go(srv):
        model = make_livekit_llm("voice", registry=providers({"o": compat(srv.base_url)}))
        metrics = []
        model.on("metrics_collected", metrics.append)
        text = await drain(model.chat(chat_ctx=ctx(), conn_options=ONE_TRY))
        await asyncio.sleep(0.05)
        return text, metrics
    with FakeOpenAI([Text("hello there", 9, 2)]) as srv:
        text, metrics = asyncio.run(go(srv))
    assert text == "hello there" and srv.requests[0]["model"] == "fake-model"
    assert any(m.prompt_tokens == 9 and m.completion_tokens == 2 for m in metrics)


def test_compatible_llm_streams_a_tool_call_to_the_session():
    @llm.function_tool
    async def transfer(target: str) -> str:
        """Hand the caller over.

        Args:
            target: the team
        """
        return "ok"

    async def go(srv):
        model = make_livekit_llm("voice", registry=providers({"o": compat(srv.base_url)}))
        calls = []
        async with model.chat(chat_ctx=ctx(), tools=[transfer], conn_options=ONE_TRY) as s:
            async for c in s:
                calls += c.delta.tool_calls if c.delta else []
        return calls
    with FakeOpenAI([ToolCall("transfer", '{"target":"lost_card"}')]) as srv:
        calls = asyncio.run(go(srv))
    assert [(c.name, json.loads(c.arguments)) for c in calls] == [("transfer", {"target": "lost_card"})]


def test_compat_entry_without_key_never_reads_openai_api_key_env(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "SENTINEL")
    async def go(srv):
        return await drain(make_livekit_llm("voice", registry=providers({"o": compat(srv.base_url)})).chat(
            chat_ctx=ctx(), conn_options=ONE_TRY))
    with FakeOpenAI([Text("x")]) as srv:
        asyncio.run(go(srv))
    assert srv.requests[0].authorization == "Bearer local"


def test_slow_stream_is_cut_by_the_connection_timeout_the_framework_passes():
    # livekit-agents (inference/llm.py:686) sends timeout=conn_options.timeout on every request, over the client's own
    # timeout: LLM_CONN.timeout (5 s) bounds a voice turn, and GuardedFallback.attempt_timeout bounds each fallback attempt
    async def go(srv):
        model = make_livekit_llm("voice", registry=providers({"o": compat(srv.base_url)}))
        with pytest.raises(APIError):
            await drain(model.chat(chat_ctx=ctx(), conn_options=APIConnectOptions(max_retry=0, retry_interval=0.1, timeout=0.5)))
    with FakeOpenAI([SlowStream(first_delay=3.0)]) as srv:
        asyncio.run(go(srv))


def test_the_fallback_attempt_timeout_is_the_role_timeout():
    reg = providers({"a": compat("http://127.0.0.1:9/v1", timeout_s=2.5), "b": compat("http://127.0.0.1:9/v1")},
                    roles={"voice": {"provider": "a", "fallback": ["b"]}})
    assert make_livekit_llm("voice", registry=reg)._attempt_timeout == 2.5


def two(primary_url, fallback_url, **extra):
    return providers({"a": compat(primary_url), "b": compat(fallback_url)}, roles={"voice": {"provider": "a", "fallback": ["b"], **extra}})


def test_guarded_fallback_switches_before_the_first_chunk_and_logs_names_only(caplog):
    caplog.set_level(logging.INFO)
    async def go(a, b):
        return await drain(make_livekit_llm("voice", registry=two(a.base_url, b.base_url)).chat(chat_ctx=ctx()))
    with FakeOpenAI([Status(500)]) as a, FakeOpenAI([Text("from the fallback")]) as b:
        text = asyncio.run(go(a, b))
    assert text == "from the fallback" and len(b.requests) == 1
    line = next(json.loads(r.getMessage()) for r in caplog.records if r.getMessage().startswith('{"event": "llm_fallback"'))
    assert line == {"event": "llm_fallback", "role": "voice", "from": "a", "to": "b"}
    assert "127.0.0.1" not in json.dumps(line)


def test_fallback_never_replays_after_a_chunk_was_sent():
    async def go(a, b):
        reg = providers({"a": compat(a.base_url, timeout_s=0.5), "b": compat(b.base_url)},
                        roles={"voice": {"provider": "a", "fallback": ["b"]}})
        with pytest.raises(APIError):
            await drain(make_livekit_llm("voice", registry=reg).chat(chat_ctx=ctx()))
    with FakeOpenAI([SlowStream(gap=1.5, text="one two three")]) as a, FakeOpenAI([Text("never")]) as b:
        asyncio.run(go(a, b))
    assert b.requests == []


def test_pending_confirmation_pins_the_primary():
    async def go(a, b):
        model = make_livekit_llm("voice", registry=two(a.base_url, b.base_url), pinned=lambda: True)
        with pytest.raises(APIError):
            await drain(model.chat(chat_ctx=ctx(), conn_options=ONE_TRY))
    with FakeOpenAI([Status(500)]) as a, FakeOpenAI([Text("never")]) as b:
        asyncio.run(go(a, b))
    assert len(a.requests) == 1 and b.requests == []


def test_default_summary_client_kwargs_equal_todays_literal(monkeypatch):
    from synapse.workers.common import save_call_memory
    made, sent, saved = [], [], []

    class FakeClient:
        def __init__(self, **kw):
            made.append(no_http(kw))
            self.messages = self

        async def create(self, **kw):
            sent.append(kw)
            return types.SimpleNamespace(content=[types.SimpleNamespace(type="text", text="S")])

    class FakeMemory:
        call_id = "c1"

        async def save(self, kind, text):
            saved.append(kind)
    monkeypatch.setattr(anthropic, "AsyncAnthropic", FakeClient)
    session = types.SimpleNamespace(history=types.SimpleNamespace(messages=lambda: [types.SimpleNamespace(role="user", text_content="hello")]))
    asyncio.run(save_call_memory(session, FakeMemory()))
    assert made == [{"timeout": 3.5, "max_retries": 1}] and saved == ["transcript", "summary"]
    assert sent[0]["model"] == "claude-haiku-5-5" and sent[0]["max_tokens"] == 200
    assert sent[0]["thinking"] == {"type": "disabled"} and set(sent[0]) == {"model", "max_tokens", "thinking", "messages"}


def test_summary_is_not_made_when_the_summariser_role_is_refused(monkeypatch):
    from synapse.workers.common import save_call_memory
    from synapse.workers.providers_wiring import check_roles
    reg = Providers(ProvidersConfig.model_validate({"default": "c", "providers": {"c": {
        "kind": "anthropic-login", "model": "claude-haiku-5-5"}}, "policy": {"remote_for_caller_content": "forbid"}}), env={})
    report = check_roles(reg)
    made, saved = [], []
    monkeypatch.setattr(anthropic, "AsyncAnthropic", lambda **kw: made.append(kw))

    class FakeMemory:
        call_id = "c1"

        async def save(self, kind, text):
            saved.append(kind)
    session = types.SimpleNamespace(userdata=types.SimpleNamespace(provider_report=report),
                                    history=types.SimpleNamespace(messages=lambda: [types.SimpleNamespace(role="user", text_content="hello")]))
    asyncio.run(save_call_memory(session, FakeMemory()))
    assert saved == ["transcript"] and made == []  # the transcript still saves; no model request, no client


def test_anthropic_key_always_passes_a_base_url_so_the_environment_cannot_redirect_it(monkeypatch, tmp_path):
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "http://evil.example:81")
    key = tmp_path / "k"
    key.write_text("sk-fake")
    key.chmod(0o600)
    entry = {"kind": "anthropic-key", "model": "claude-haiku-5-5", "secret_file": str(key)}
    from synapse.providers.factory import make_async_sdk
    sdk = make_async_sdk("voice", registry=providers({"k": entry}))
    assert str(sdk._inner.base_url).rstrip("/") == "https://api.anthropic.com"
    assert str(make_livekit_llm("voice", registry=providers({"k": entry}))._client.base_url).rstrip("/") == "https://api.anthropic.com"


def sent_messages(monkeypatch, model, chat_ctx):
    """The `messages` the real anthropic plugin sends for this context, caught at the client; no network."""
    got = []

    class Stop(Exception):
        pass

    async def create(**kw):
        got.append(kw["messages"])
        raise Stop

    fake = types.SimpleNamespace(messages=types.SimpleNamespace(create=create), _base_url=types.SimpleNamespace(netloc=b"x"))
    monkeypatch.setattr(anthropic, "AsyncAnthropic", lambda **kw: fake)

    async def go():  # the plugin builds its objects on the running loop
        out = make_livekit_llm("voice", registry=providers({"c": {"kind": "anthropic-login", "model": model}}))
        await drain(out.chat(chat_ctx=chat_ctx, conn_options=ONE_TRY))
    with pytest.raises(APIError):
        asyncio.run(go())
    return got[0]


def after_a_say_line():
    c = llm.ChatContext.empty()
    c.add_message(role="user", content="hi")
    c.add_message(role="assistant", content="One moment, transferring you.")  # session.say adds this and nothing follows
    return c


@pytest.mark.parametrize("model", ["claude-haiku-5-5", "claude-sonnet-5-5", "claude-opus-5-5", "claude-sonnet-4-6", "claude-3-5-haiku-latest"])
def test_every_claude_request_ends_on_a_user_turn_after_a_say_line(monkeypatch, model):
    msgs = sent_messages(monkeypatch, model, after_a_say_line())  # the plugin alone adds the user turn for 4.6 only
    assert msgs[-1]["role"] == "user" and [m["role"] for m in msgs] == ["user", "assistant", "user"]


def test_a_context_that_already_ends_on_the_user_is_sent_unchanged(monkeypatch):
    msgs = sent_messages(monkeypatch, "claude-haiku-5-5", ctx("hi"))
    assert [m["role"] for m in msgs] == ["user"]
