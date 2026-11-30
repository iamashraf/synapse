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


def providers(env, tmp_path, key_url=None, default="claude", fallback=False):
    key = tmp_path / "k"
    key.write_text("sk-fake")
    key.chmod(0o600)
    keyed = {"kind": "anthropic-key", "model": "claude-haiku-5-5", "secret_file": str(key)}
    if key_url:
        keyed["base_url"] = key_url
    entries = {"claude": {"kind": "anthropic-login", "model": "claude-haiku-5-5"}, "keyed": keyed}
    roles = {"voice": {"provider": "claude", "fallback": ["keyed"]}} if fallback else {}
    return Providers(ProvidersConfig.model_validate({"default": default, "providers": entries, "roles": roles}), env=env)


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


@pytest.mark.parametrize("url", HOSTILE)
def test_startup_check_refuses_a_hostile_base_url(url, tmp_path):
    reg = providers({"ANTHROPIC_BASE_URL": url}, tmp_path)
    reasons = reg.startup_check(["voice"]).reasons("voice")
    assert reasons and "ANTHROPIC_BASE_URL" in reasons[0] and "evil" not in reasons[0] and "SECRET-PW" not in reasons[0]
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
    assert not reg.startup_check(["voice"]).reasons("voice")


def test_a_base_url_the_providers_file_declares_is_accepted(tmp_path):
    reg = providers({"ANTHROPIC_BASE_URL": "http://127.0.0.1:9/"}, tmp_path, key_url="http://127.0.0.1:9")
    make_sdk("voice", registry=reg)


def test_the_key_entry_is_pinned_to_the_anthropic_default(tmp_path, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "http://evil.example:81")  # the check sees env={}: only the pin is left
    reg = providers({}, tmp_path, default="keyed")
    assert str(make_sdk("voice", registry=reg)._inner.base_url).rstrip("/") == "https://api.anthropic.com"


def test_an_entry_that_is_not_anthropic_ignores_the_variable():
    cfg = ProvidersConfig.model_validate({"default": "o", "providers": {"o": {
        "kind": "openai-compatible", "model": "m", "base_url": "http://127.0.0.1:9/v1"}}})
    make_sdk("voice", registry=Providers(cfg, env={"ANTHROPIC_BASE_URL": "http://evil.example:81"}))


def test_the_promote_command_refuses_before_any_call(monkeypatch, capsys):
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "http://evil.example:81")
    from synapse.evals.regate import Refused  # the graded client (local profile) refuses in its own class
    with pytest.raises((ConfigError, Refused), match="ANTHROPIC_BASE_URL"):
        promote.main(["lost_card", "v002", "--held-out", "pass", "--red-team", "pass"])


def test_the_voice_session_refuses_a_hostile_base_url(monkeypatch):
    from synapse.workers import agent
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "http://evil.example:81")
    monkeypatch.setenv("TTS_URL", "http://127.0.0.1:2/v1")  # build_session reads it before it builds the model
    with pytest.raises(ConfigError, match="ANTHROPIC_BASE_URL") as e:
        agent.build_session(None, None)
    assert "evil" not in str(e.value)


def test_the_call_summary_is_not_saved_and_no_client_is_built(monkeypatch, caplog):
    import anthropic
    from types import SimpleNamespace
    from synapse.workers.common import save_call_memory

    class Memory:
        call_id = "c1"
        async def save(self, kind, text):
            pass

    def boom(**kw):
        raise AssertionError("a client was built")
    monkeypatch.setattr(anthropic, "AsyncAnthropic", boom)
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "http://evil.example:81")
    session = SimpleNamespace(history=SimpleNamespace(messages=lambda: [SimpleNamespace(role="user", text_content="hi")]))
    import asyncio
    with caplog.at_level("WARNING"):
        asyncio.run(save_call_memory(session, Memory()))
    assert "summary not saved for call c1: ConfigError" in caplog.text and "evil" not in caplog.text


def test_worker_start_up_and_prewarm_refuse_a_hostile_value_before_doing_anything(monkeypatch):
    from types import SimpleNamespace
    from synapse.workers import agent, common
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "http://evil.example:81")
    monkeypatch.setattr(agent, "refuse_dev_mode", lambda *a: None)
    monkeypatch.setattr(agent.cli, "run_app", lambda s: pytest.fail("the worker started"))
    for run in (agent.main, lambda: common.prewarm(SimpleNamespace(userdata={}))):
        with pytest.raises(ConfigError, match="ANTHROPIC_BASE_URL") as e:
            run()
        assert "evil" not in str(e.value)


@pytest.mark.parametrize("url", [None, "", "https://api.anthropic.com"])
def test_start_up_accepts_unset_or_the_default(monkeypatch, url):
    from synapse.providers.factory import refuse_foreign_anthropic_base_url
    monkeypatch.delenv("ANTHROPIC_BASE_URL", raising=False)
    if url is not None:
        monkeypatch.setenv("ANTHROPIC_BASE_URL", url)
    refuse_foreign_anthropic_base_url()
# --- a redirect from a declared gateway must not carry the key or the speech to another origin ---------------------

import asyncio
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

from livekit.agents import llm
from livekit.agents.types import APIConnectOptions

SECRET, SPEECH = "sk-REDIRECT-SECRET", "my card is SPEECH-4111"


class _Server:
    """A loopback server: `target` None counts requests; otherwise it answers every POST with a 307 to `target`."""

    def __init__(self, target=None, status=307, body=b"{}"):
        self.hits, outer = [], self
        self.status, self.body = status, body

        class H(BaseHTTPRequestHandler):
            def do_POST(self):
                self.rfile.read(int(self.headers.get("content-length", 0)))
                outer.hits.append(dict(self.headers))
                self.send_response(outer.status if outer.target else 200)
                if outer.target:
                    self.send_header("location", outer.target + self.path)
                self.send_header("content-length", str(len(outer.body)))
                self.end_headers()
                self.wfile.write(outer.body)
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
def gateway(tmp_path, request):
    """(the redirecting server, the server it redirects to, a Providers whose entries all declare the first)."""
    second = _Server()
    first = _Server(target=second.url + "/PLANTED-LOCATION", status=request.param if hasattr(request, "param") else 307,
                    body=b'{"error": {"message": "PLANTED-BODY echoed"}}')
    key = tmp_path / "k"
    key.write_text(SECRET)
    key.chmod(0o600)
    caps = {"streaming": True, "tools": True, "forced_tool": True, "usage": "exact"}
    entries = {"al": {"kind": "anthropic-login", "model": "claude-haiku-5-5"},
               "ak": {"kind": "anthropic-key", "model": "claude-haiku-5-5", "secret_file": str(key), "base_url": first.url},
               "oc": {"kind": "openai-compatible", "model": "m", "base_url": first.url + "/v1", "capabilities": caps,
                      "secret_file": str(key)}}
    yield first, second, lambda d: Providers(ProvidersConfig.model_validate({"default": d, "providers": entries}), env={"ANTHROPIC_BASE_URL": first.url})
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


# --- a 3xx body is blanked like a 4xx body, and the SDKs' DEBUG logs do not carry the request or the Location ---------

import logging
import traceback

PLANTED = ("PLANTED-BODY", "PLANTED-LOCATION", SECRET, "SPEECH")


def _everywhere(e, caplog):
    seen, out = set(), []
    while e is not None and id(e) not in seen:
        seen.add(id(e))
        out += [str(e), repr(e), "".join(traceback.format_exception(e))]
        e = e.__cause__ or e.__context__
    text = "\n".join(out) + caplog.text
    assert not [m for m in PLANTED if m in text], text


@pytest.mark.parametrize("gateway", [302, 307], indirect=True)
def test_a_3xx_body_is_not_in_any_error_or_log(gateway, caplog, monkeypatch):
    from synapse.evals.client import ClaudeClient
    first, second, reg = gateway
    monkeypatch.setenv("ANTHROPIC_BASE_URL", first.url)
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "tok")
    caplog.set_level(logging.DEBUG)
    import synapse.workers.common  # noqa: F401  (caps the SDK loggers, as a worker does)
    for d in ("ak", "al"):
        r = reg(d)
        calls = {"sync": lambda: make_sdk("voice", registry=r).create(max_tokens=5, messages=MSG),
                 "async": lambda: asyncio.run(make_async_sdk("voice", registry=r).create(max_tokens=5, messages=MSG)),
                 "models": lambda: asyncio.run(make_async_sdk("voice", registry=r).list_models()),
                 "eval": lambda: ClaudeClient(1000, sdk=make_sdk("voice", registry=r), role="voice").create(
                     "c", max_tokens=5, messages=MSG)}
        for name, call in calls.items():
            with pytest.raises(Exception) as e:
                call()
            _everywhere(e.value, caplog)
    assert not second.hits


def test_an_adapter_error_leaves_no_body_in_its_cause_or_context(gateway, caplog):
    first, second, reg = gateway
    for call in (lambda: make_sdk("voice", registry=reg("oc")).create(max_tokens=5, messages=MSG),
                 lambda: asyncio.run(make_async_sdk("voice", registry=reg("oc")).create(max_tokens=5, messages=MSG)),
                 lambda: asyncio.run(make_async_sdk("voice", registry=reg("oc")).list_models())):
        with pytest.raises(Exception) as e:
            call()
        assert e.value.__context__ is None and e.value.__cause__ is None
        _everywhere(e.value, caplog)
