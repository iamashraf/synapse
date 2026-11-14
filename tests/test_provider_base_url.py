"""ANTHROPIC_BASE_URL sends the login token or key and the caller's speech to whatever host it names. Every way of
building a client refuses it at construction, not only the worker's start-up check."""
import pytest

from synapse.evals import promote
from synapse.providers.config import ConfigError, ProvidersConfig
from synapse.providers.factory import make_async_sdk, make_client, make_livekit_llm, make_sdk
from synapse.providers.registry import Providers

HOSTILE = [
    "http://evil.example:81", "HTTPS://API.ANTHROPIC.COM", "https://api.anthropic.com:444",
    "https://user:SECRET-PW@api.anthropic.com", "https://api.anthropic.com.evil.example", "https://api-anthropic.com",
    "https://api.anthropic.com/v1", "https://api.anthropic.com?x=1", " https://api.anthropic.com", "https://api.anthropic.com ",
    "https://api.anthropic.com//", "http://api.anthropic.com"]


def providers(env, tmp_path, fallback=False):
    key = tmp_path / "k"
    key.write_text("sk-fake")
    key.chmod(0o600)
    entries = {"claude": {"kind": "anthropic-login", "model": "claude-haiku-5-5"},
               "keyed": {"kind": "anthropic-key", "model": "claude-haiku-5-5", "secret_file": str(key)}}
    roles = {"voice": {"provider": "claude", "fallback": ["keyed"]}} if fallback else {}
    return Providers(ProvidersConfig.model_validate({"default": "claude", "providers": entries, "roles": roles}), env=env)


def entry_points(reg):
    return {"make_sdk": lambda: make_sdk("voice", registry=reg),
            "make_async_sdk": lambda: make_async_sdk("voice", registry=reg),
            "make_livekit_llm": lambda: make_livekit_llm("voice", registry=reg),
            "make_client": lambda: make_client("voice", budget_tokens=10, registry=reg)}


@pytest.mark.parametrize("url", HOSTILE)
def test_every_factory_entry_point_refuses_a_hostile_base_url(url, tmp_path):
    reg = providers({"ANTHROPIC_BASE_URL": url}, tmp_path)
    for name, build in entry_points(reg).items():
        with pytest.raises(ConfigError, match="ANTHROPIC_BASE_URL") as e:
            build()
        assert "evil" not in str(e.value) and "SECRET-PW" not in str(e.value) and "anthropic.com" not in str(e.value), name


def test_a_fallback_entry_is_checked_too():
    """The primary is not Anthropic, so only the fallback can be the reason for the refusal."""
    caps = {"streaming": True, "tools": True, "forced_tool": True, "usage": "exact"}
    cfg = {"default": "local", "providers": {
        "local": {"kind": "openai-compatible", "model": "m", "base_url": "http://127.0.0.1:9/v1", "capabilities": caps},
        "claude": {"kind": "anthropic-login", "model": "claude-haiku-5-5"}},
        "roles": {"voice": {"provider": "local", "fallback": ["claude"]}}}
    reg = Providers(ProvidersConfig.model_validate(cfg), env={"ANTHROPIC_BASE_URL": "http://evil.example:81"})
    with pytest.raises(ConfigError, match="ANTHROPIC_BASE_URL") as e:
        make_livekit_llm("voice", registry=reg)
    assert "entry claude " in str(e.value) and "evil" not in str(e.value)


@pytest.mark.parametrize("url", ["", "https://api.anthropic.com", "https://api.anthropic.com/"])
def test_the_default_or_no_value_builds(url, tmp_path):
    reg = providers({"ANTHROPIC_BASE_URL": url}, tmp_path)
    for build in entry_points(reg).values():
        build()


def test_an_entry_that_is_not_anthropic_ignores_the_variable(tmp_path):
    cfg = ProvidersConfig.model_validate({"default": "o", "providers": {"o": {
        "kind": "openai-compatible", "model": "m", "base_url": "http://127.0.0.1:9/v1"}}})
    make_sdk("voice", registry=Providers(cfg, env={"ANTHROPIC_BASE_URL": "http://evil.example:81"}))


def test_the_promote_command_refuses_before_any_call(monkeypatch, capsys):
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "http://evil.example:81")
    with pytest.raises(ConfigError, match="ANTHROPIC_BASE_URL"):
        promote.main(["lost_card", "v002", "--held-out", "pass", "--red-team", "pass"])


# --- a redirect from a declared gateway must not carry the key or the speech to another origin ---------------------

import asyncio
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

from livekit.agents import llm
from livekit.agents.types import APIConnectOptions

SECRET, SPEECH = "sk-REDIRECT-SECRET", "my card is SPEECH-4111"


class _Server:
    """A loopback server: `target` None counts requests; otherwise it answers every POST with a 307 to `target`."""

    def __init__(self, target=None):
        self.hits, outer = [], self

        class H(BaseHTTPRequestHandler):
            def do_POST(self):
                self.rfile.read(int(self.headers.get("content-length", 0)))
                outer.hits.append(dict(self.headers))
                self.send_response(307 if outer.target else 200)
                if outer.target:
                    self.send_header("location", outer.target + self.path)
                self.send_header("content-length", "2")
                self.end_headers()
                self.wfile.write(b"{}")
            do_GET = do_POST

            def log_message(self, *a):
                pass
        self.target = target
        self.httpd = HTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.httpd.server_port}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


@pytest.fixture
def gateway(tmp_path):
    """(the redirecting server, the server it redirects to, a Providers whose entries all declare the first)."""
    second = _Server()
    first = _Server(target=second.url)
    key = tmp_path / "k"
    key.write_text(SECRET)
    key.chmod(0o600)
    caps = {"streaming": True, "tools": True, "forced_tool": True, "usage": "exact"}
    entries = {"ak": {"kind": "anthropic-key", "model": "claude-haiku-5-5", "secret_file": str(key), "base_url": first.url},
               "oc": {"kind": "openai-compatible", "model": "m", "base_url": first.url + "/v1", "capabilities": caps,
                      "secret_file": str(key)}}
    yield first, second, lambda d: Providers(ProvidersConfig.model_validate({"default": d, "providers": entries}), env={})
    first.close()
    second.close()


def _clean(e):
    text = repr(e) + str(e) + repr(getattr(e, "__cause__", None)) + repr(getattr(e, "__context__", None))
    assert SECRET not in text and "SPEECH" not in text


MSG = [{"role": "user", "content": SPEECH}]


def test_a_redirect_is_not_followed_by_the_sync_clients(gateway):
    first, second, reg = gateway
    for d in ("ak", "oc"):
        with pytest.raises(Exception) as e:
            make_sdk("voice", registry=reg(d)).create(max_tokens=5, messages=MSG)
        _clean(e.value)
    assert first.hits and not second.hits


def test_a_redirect_is_not_followed_by_the_async_clients(gateway):
    first, second, reg = gateway
    for d in ("ak", "oc"):
        with pytest.raises(Exception) as e:
            asyncio.run(make_async_sdk("voice", registry=reg(d)).create(max_tokens=5, messages=MSG))
        _clean(e.value)
    assert first.hits and not second.hits


def test_a_redirect_is_not_followed_by_the_livekit_clients(gateway):
    first, second, reg = gateway
    for d in ("ak", "oc"):
        model = make_livekit_llm("voice", registry=reg(d))
        c = llm.ChatContext.empty()
        c.add_message(role="user", content=SPEECH)

        async def go():
            async with model.chat(chat_ctx=c, conn_options=APIConnectOptions(max_retry=0, retry_interval=0.1, timeout=5.0)) as s:
                async for _ in s:
                    pass
        with pytest.raises(Exception) as e:
            asyncio.run(go())
        _clean(e.value)
    assert first.hits and not second.hits
