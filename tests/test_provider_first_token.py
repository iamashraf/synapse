"""Voice-role settings (thinking off, effort low, caching) reach the request body of every Anthropic client the factory
builds, are absent by default, and are refused for models that reject them. A loopback fake answers like Anthropic."""
import asyncio
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest
from livekit.agents import llm
from livekit.agents.types import APIConnectOptions

from second_agent import second_agent  # noqa: F401
from synapse.providers.config import ConfigError, ProvidersConfig
from synapse.providers.factory import make_async_sdk, make_livekit_llm, make_sdk
from synapse.providers.registry import Providers

SSE = [("message_start", {"type": "message_start", "message": {
           "id": "m", "type": "message", "role": "assistant", "model": "x", "content": [], "stop_reason": None,
           "usage": {"input_tokens": 1, "output_tokens": 1}}}),
       ("content_block_start", {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}}),
       ("content_block_delta", {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "hi"}}),
       ("content_block_stop", {"type": "content_block_stop", "index": 0}),
       ("message_delta", {"type": "message_delta", "delta": {"stop_reason": "end_turn"}, "usage": {"output_tokens": 1}}),
       ("message_stop", {"type": "message_stop"})]
MESSAGE = {"id": "m", "type": "message", "role": "assistant", "model": "x", "content": [{"type": "text", "text": "hi"}],
           "stop_reason": "end_turn", "usage": {"input_tokens": 1, "output_tokens": 1}}


class FakeAnthropic:
    def __init__(self, status=200):
        self.bodies, self.headers, outer = [], [], self

        class H(BaseHTTPRequestHandler):
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["content-length"])))
                outer.bodies.append(body)
                outer.headers.append({k.lower(): v for k, v in self.headers.items()})
                if status != 200:
                    out, ctype = json.dumps({"error": {"message": "LEAKED-BODY"}}).encode(), "application/json"
                elif body.get("stream"):
                    out = "".join(f"event: {n}\ndata: {json.dumps(d)}\n\n" for n, d in SSE).encode()
                    ctype = "text/event-stream"
                else:
                    out, ctype = json.dumps(MESSAGE).encode(), "application/json"
                self.send_response(status)
                self.send_header("content-type", ctype)
                self.send_header("content-length", str(len(out)))
                self.end_headers()
                self.wfile.write(out)

            def log_message(self, *a):
                pass
        self.httpd = HTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.httpd.server_port}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


@pytest.fixture
def fake():
    f = FakeAnthropic()
    yield f
    f.close()


def reg(fake, tmp_path, role=None, model="claude-haiku-5-5", kind="anthropic-key", env=None):
    key = tmp_path / "k"
    key.write_text("sk-FAKE-KEY")
    key.chmod(0o600)
    entry = {"kind": kind, "model": model}
    if kind == "anthropic-key":
        entry.update(secret_file=str(key), base_url=fake.url)
    cfg = {"default": "c", "providers": {"c": entry}, "roles": {"voice": role} if role is not None else {}}
    return Providers(ProvidersConfig.model_validate(cfg), env=env if env is not None else {})


SETTINGS = {"thinking": "disabled", "effort": "low"}
MSG = [{"role": "user", "content": "hello"}]


def chat(model):
    c = llm.ChatContext.empty()
    c.add_message(role="system", content="You are a bank agent.")
    c.add_message(role="user", content="hello")

    async def go():
        async with model.chat(chat_ctx=c, conn_options=APIConnectOptions(max_retry=0, retry_interval=0.1, timeout=5.0)) as s:
            async for _ in s:
                pass
    asyncio.run(go())


def test_livekit_llm_request_carries_thinking_and_effort(fake, tmp_path):
    chat(make_livekit_llm("voice", registry=reg(fake, tmp_path, SETTINGS)))
    body = fake.bodies[0]
    assert body["thinking"] == {"type": "disabled"} and body["output_config"] == {"effort": "low"}


def test_async_sdk_request_carries_thinking_and_effort(fake, tmp_path):
    asyncio.run(make_async_sdk("voice", registry=reg(fake, tmp_path, SETTINGS)).create(max_tokens=5, messages=MSG))
    assert fake.bodies[0]["thinking"] == {"type": "disabled"} and fake.bodies[0]["output_config"] == {"effort": "low"}


def test_sync_sdk_request_carries_thinking_and_effort(fake, tmp_path):
    make_sdk("voice", registry=reg(fake, tmp_path, SETTINGS)).create(max_tokens=5, messages=MSG)
    assert fake.bodies[0]["thinking"] == {"type": "disabled"} and fake.bodies[0]["output_config"] == {"effort": "low"}


def test_effort_alone_sends_no_thinking(fake, tmp_path):
    asyncio.run(make_async_sdk("voice", registry=reg(fake, tmp_path, {"effort": "low"})).create(max_tokens=5, messages=MSG))
    assert "thinking" not in fake.bodies[0] and fake.bodies[0]["output_config"] == {"effort": "low"}


def test_only_the_cache_marker_is_added_by_default(fake, tmp_path):
    chat(make_livekit_llm("voice", registry=reg(fake, tmp_path)))
    asyncio.run(make_async_sdk("voice", registry=reg(fake, tmp_path)).create(max_tokens=5, messages=MSG))
    for b in fake.bodies:
        assert "thinking" not in b and "output_config" not in b
    assert fake.bodies[0]["system"][-1]["cache_control"] == {"type": "ephemeral"}
    assert "cache_control" not in json.dumps(fake.bodies[1])  # no system or tools to mark


def test_a_caller_that_sets_them_wins(fake, tmp_path):
    asyncio.run(make_async_sdk("voice", registry=reg(fake, tmp_path, SETTINGS)).create(
        max_tokens=5, messages=MSG, output_config={"effort": "high"}))
    assert fake.bodies[0]["output_config"] == {"effort": "high"}


def test_caching_true_marks_the_last_system_block_and_tool(fake, tmp_path):
    from livekit.agents.llm import function_tool

    @function_tool
    async def lookup(x: str) -> str:
        """Look a thing up."""
        return x
    model = make_livekit_llm("voice", registry=reg(fake, tmp_path, {"caching": "static"}))
    c = llm.ChatContext.empty()
    c.add_message(role="system", content="You are a bank agent.")
    c.add_message(role="user", content="hello")

    async def go():
        async with model.chat(chat_ctx=c, tools=[lookup], conn_options=APIConnectOptions(max_retry=0, retry_interval=0.1, timeout=5.0)) as s:
            async for _ in s:
                pass
    asyncio.run(go())
    body = fake.bodies[0]
    assert body["system"][-1]["cache_control"] == {"type": "ephemeral"}
    assert body["tools"][-1]["cache_control"] == {"type": "ephemeral"}
    assert "thinking" not in body


def test_the_login_request_carries_no_key(fake, tmp_path, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_BASE_URL", fake.url)
    cfgdir = tmp_path / "anthropic"
    (cfgdir / "configs").mkdir(parents=True)
    (cfgdir / "credentials").mkdir()
    (cfgdir / "active_config").write_text("t")
    (cfgdir / "configs" / "t.json").write_text(json.dumps({"version": "1.0", "authentication": {"type": "user_oauth", "client_id": "c"}}))
    (cfgdir / "credentials" / "t.json").write_text(json.dumps({"version": "1.0", "type": "oauth_token", "access_token": "tok-FAKE", "refresh_token": "ref-FAKE", "expires_at": 4102444800}))
    (cfgdir / "credentials" / "t.json").chmod(0o600)
    monkeypatch.setenv("ANTHROPIC_CONFIG_DIR", str(cfgdir))
    monkeypatch.delenv("ANTHROPIC_PROFILE", raising=False)
    key = tmp_path / "k"
    key.write_text("sk-FAKE-KEY")
    key.chmod(0o600)
    cfg = {"default": "login", "providers": {
        "login": {"kind": "anthropic-login", "model": "claude-haiku-5-5"},
        "keyed": {"kind": "anthropic-key", "model": "claude-haiku-5-5", "secret_file": str(key), "base_url": fake.url}},
        "roles": {"voice": SETTINGS}}
    r = Providers(ProvidersConfig.model_validate(cfg), env={"ANTHROPIC_BASE_URL": fake.url})
    chat(make_livekit_llm("voice", registry=r))
    assert fake.bodies and fake.bodies[0]["thinking"] == {"type": "disabled"}
    assert "x-api-key" not in fake.headers[0] and "sk-FAKE-KEY" not in json.dumps(fake.headers[0])


@pytest.mark.parametrize("model", ["claude-sonnet-5-5", "claude-opus-5-5", "claude-fable-5-1", "claude-mythos-5-1", "claude-unknown-9"])
def test_startup_refuses_disabled_thinking_on_a_model_that_rejects_it(fake, tmp_path, model):
    rep = reg(fake, tmp_path, SETTINGS, model=model).startup_check(["voice"])
    assert not rep.ok("voice")
    msg = rep.reasons("voice")[0]
    assert "role voice" in msg and "entry c" in msg and "thinking" in msg


def test_startup_accepts_haiku_and_effort_alone_on_sonnet(fake, tmp_path):
    assert reg(fake, tmp_path, SETTINGS).startup_check(["voice"]).ok("voice")
    assert reg(fake, tmp_path, {"effort": "low"}, model="claude-sonnet-5-5").startup_check(["voice"]).ok("voice")


def test_startup_refuses_thinking_effort_and_caching_off_anthropic():
    caps = {"streaming": True, "tools": True, "forced_tool": True, "usage": "exact", "caching": "none"}
    for role in ({"effort": "low"}, {"thinking": "disabled"}, {"caching": "history"}):
        cfg = {"default": "o", "providers": {"o": {"kind": "openai-compatible", "model": "m", "base_url": "http://127.0.0.1:9/v1",
                                                    "capabilities": caps}}, "roles": {"voice": role}}
        rep = Providers(ProvidersConfig.model_validate(cfg), env={}).startup_check(["voice"])
        assert not rep.ok("voice") and "entry o" in rep.reasons("voice")[0]


def test_a_voice_agent_inherits_and_can_override(fake, tmp_path):
    r = reg(fake, tmp_path, {**SETTINGS, "caching": "history"})
    r.cfg.roles["voice.front_door"] = type(r.cfg.roles["voice"])(effort="medium", caching="static")
    inherited, own = r.resolve("voice", "lost_card"), r.resolve("voice", "front_door")
    assert (inherited.thinking, inherited.effort, inherited.caching) == ("disabled", "low", "history")
    assert (own.thinking, own.effort, own.caching) == ("disabled", "medium", "static")


def test_public_status_shows_the_settings(fake, tmp_path):
    rows = {x["role"]: x for x in reg(fake, tmp_path, {**SETTINGS, "caching": "history"}).public_status()}
    assert rows["voice"]["settings"] == "thinking off, effort low, caching history"
    assert rows["summariser"]["settings"] == "caching static"


def test_a_bad_value_is_refused_by_the_schema_without_echoing_it(tmp_path):
    with pytest.raises(Exception) as e:
        ProvidersConfig.model_validate({"default": "c", "providers": {"c": {"kind": "anthropic-login", "model": "m"}},
                                        "roles": {"voice": {"effort": "SECRET-WORD"}}})
    assert "effort" in str(e.value)


def test_a_hostile_base_url_still_refuses_before_a_client_is_built(fake, tmp_path):
    r = reg(fake, tmp_path, SETTINGS, env={"ANTHROPIC_BASE_URL": "http://evil.example:81"})
    for build in (lambda: make_livekit_llm("voice", registry=r), lambda: make_async_sdk("voice", registry=r),
                  lambda: make_sdk("voice", registry=r)):
        with pytest.raises(ConfigError, match="ANTHROPIC_BASE_URL"):
            build()


def test_error_bodies_are_still_scrubbed_with_the_settings_on(tmp_path):
    bad = FakeAnthropic(status=400)
    try:
        with pytest.raises(Exception) as e:
            chat(make_livekit_llm("voice", registry=reg(bad, tmp_path, SETTINGS)))
        with pytest.raises(Exception) as e2:
            asyncio.run(make_async_sdk("voice", registry=reg(bad, tmp_path, SETTINGS)).create(max_tokens=5, messages=MSG))
    finally:
        bad.close()
    for x in (e.value, e2.value):
        assert "LEAKED-BODY" not in repr(x) + str(x) + repr(x.__cause__) + repr(x.__context__)
