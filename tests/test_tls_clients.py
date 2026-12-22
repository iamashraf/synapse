"""Every client hop: an https URL gets mutual TLS, an http URL stays plain unless SYNAPSE_REQUIRE_TLS=1, Anthropic always has an explicit trust."""
import asyncio
import re
import ssl
from pathlib import Path
from types import SimpleNamespace

import aiohttp
import anthropic
import httpx
import openai
import pytest
from fastapi import FastAPI

from synapse.tls import clients
from synapse.tls.asgi import Listener
from synapse.tls.client import AsyncRotatingTransport, RotatingTransport
from tests.tlsutil import NOW, LiveServer, make_pki
from scan_roots import SYNAPSE, scan

ROOT = Path(__file__).resolve().parent.parent
POLICY = {"GET /calls/{call_id}/state": frozenset({"agent", "memory"})}


@pytest.fixture
def pki(tmp_path, monkeypatch):
    for name in ("TLS_CLIENT_DIR", "SYNAPSE_REQUIRE_TLS"):
        monkeypatch.delenv(name, raising=False)
    make_pki(tmp_path, NOW)
    return tmp_path / "live"


@pytest.fixture
def with_client_dir(pki, monkeypatch):
    monkeypatch.setenv("TLS_CLIENT_DIR", str(pki / "agent-client"))
    return pki


@pytest.fixture
def server(pki):
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

    @app.get("/calls/{call_id}/state")
    def state(call_id: str):
        return {"state": "verified"}
    listeners = [Listener("internal", "127.0.0.1", 0, pki / "callstate-server", True),
                 Listener("public", "127.0.0.1", 0, pki / "callstate-server", False, anonymous="browser")]
    with LiveServer(app, listeners, POLICY) as s:
        yield s


# the shared rule

def test_https_without_a_client_folder_is_refused(pki):
    for make in (clients.sync_transport, clients.async_transport):
        with pytest.raises(ValueError, match="TLS_CLIENT_DIR"):
            make("https://callstate:8803")


def test_https_gets_the_rotating_transport(with_client_dir):
    assert isinstance(clients.sync_transport("https://callstate:8803"), RotatingTransport)
    assert isinstance(clients.async_transport("https://callstate:8803"), AsyncRotatingTransport)


def test_http_is_legacy_until_the_switch(with_client_dir, monkeypatch):
    assert clients.sync_transport("http://x:1") is None and clients.async_transport("http://x:1") is None
    monkeypatch.setenv("SYNAPSE_REQUIRE_TLS", "1")
    for make in (clients.sync_transport, clients.async_transport):
        with pytest.raises(ValueError):
            make("http://x:1")


# hops 1, 2

def test_worker_clients_default_transport_follows_the_url(with_client_dir, monkeypatch):
    from synapse.workers.common import CallStateClient, MemoryClient
    from synapse.workers.knowledge_client import KnowledgeClient
    for cls in (CallStateClient, MemoryClient, KnowledgeClient):
        assert isinstance(cls("c", "t", agent="a", base_url="https://h:1")._http._transport, AsyncRotatingTransport)
        assert not isinstance(cls("c", "t", agent="a", base_url="http://h:1")._http._transport, AsyncRotatingTransport)
        given = httpx.MockTransport(lambda r: httpx.Response(200))
        assert cls("c", "t", agent="a", base_url="https://h:1", transport=given)._http._transport is given
    monkeypatch.setenv("SYNAPSE_REQUIRE_TLS", "1")
    for cls in (CallStateClient, MemoryClient, KnowledgeClient):
        with pytest.raises(ValueError):
            cls("c", "t", agent="a", base_url="http://h:1")
    monkeypatch.setenv("CALLSTATE_URL", "http://h:1")
    with pytest.raises(ValueError):
        CallStateClient("c", "t", agent="a")


def test_worker_client_reaches_a_live_mtls_service(with_client_dir, server):
    from synapse.workers.common import CallStateClient

    async def go():
        c = CallStateClient("c", "t", agent="agent", base_url=f"https://127.0.0.1:{server.ports['internal']}")
        try:
            return (await c._http.get("/calls/x/state")).json()
        finally:
            await c.aclose()
    assert asyncio.run(go()) == {"state": "verified"}


# hop 3, 4

def test_knowledge_client_default_url_gets_mtls_and_reaches_a_live_service(with_client_dir, server, monkeypatch):
    """The live-run bug: no transport, so no client certificate reached https://knowledge:8802."""
    from synapse.workers.knowledge_client import KnowledgeClient
    monkeypatch.setenv("KNOWLEDGE_URL", f"https://127.0.0.1:{server.ports['internal']}")  # the path agent.py takes

    async def go():
        c = KnowledgeClient("c", "t", agent="agent")
        try:
            return (await c._http.get("/calls/x/state")).json()
        finally:
            await c.aclose()
    assert asyncio.run(go()) == {"state": "verified"}


def test_memory_callstate_holds_one_client_and_keeps_headers_and_mapping(with_client_dir, monkeypatch):
    from synapse.memory.app import HttpCallState
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(403 if request.url.path.startswith("/calls/no/") else 200, json={"state": "verified"})
    cs = HttpCallState("http://cs:8800", transport=httpx.MockTransport(handler))
    assert cs.get_state("c1", "tok") == {"state": "verified"}
    assert seen[0].headers["authorization"] == "Bearer tok" and seen[0].headers["x-synapse-agent"] == "memory"
    with pytest.raises(PermissionError):
        cs.get_state("no", "tok")
    assert isinstance(HttpCallState("https://cs:8803")._client._transport, RotatingTransport)
    monkeypatch.setenv("SYNAPSE_REQUIRE_TLS", "1")
    with pytest.raises(ValueError):
        HttpCallState("http://cs:8800")


@pytest.mark.slow  # starts a live mTLS server
def test_memory_callstate_reaches_a_live_mtls_service(pki, server, monkeypatch):
    from synapse.memory.app import HttpCallState
    monkeypatch.setenv("TLS_CLIENT_DIR", str(pki / "memory-client"))
    assert HttpCallState(f"https://127.0.0.1:{server.ports['internal']}").get_state("x", "tok") == {"state": "verified"}


def test_knowledge_callstate_transport_follows_the_url(with_client_dir, monkeypatch):
    from synapse.knowledge.callstate_client import HttpCallState
    assert isinstance(HttpCallState("https://cs:8803")._client._transport, RotatingTransport)
    assert not isinstance(HttpCallState("http://cs:8800")._client._transport, RotatingTransport)
    given = httpx.MockTransport(lambda r: httpx.Response(200))
    assert HttpCallState("https://cs:8803", transport=given)._client._transport is given
    monkeypatch.setenv("SYNAPSE_REQUIRE_TLS", "1")
    with pytest.raises(ValueError):
        HttpCallState("http://cs:8800")


# hop 9: LiveKit dispatch, verify only

def test_livekit_dispatch_passes_a_verify_only_session_for_https_closed_with_the_dispatcher(with_client_dir, monkeypatch):
    from synapse.callstate import app as callstate
    made = []

    class FakeAPI:
        def __init__(self, url, key, secret, **kw):
            made.append((url, kw))
            self.agent_dispatch = SimpleNamespace(create_dispatch=self._dispatch)

        async def _dispatch(self, req):
            assert not made[-1][1].get("session", SimpleNamespace(closed=False)).closed

        async def aclose(self):
            pass
    monkeypatch.setattr(callstate.api, "LiveKitAPI", FakeAPI)
    monkeypatch.setenv("LIVEKIT_URL", "https://livekit:9980")
    d = callstate.LiveKitDispatcher("k", "s")
    d.dispatch("agent", "room", "{}")
    (_, kw), = made
    assert not kw["session"].closed and kw["session"].timeout.total == 10  # one shared client: it stays open between actions
    d.close()
    assert kw["session"].closed
    monkeypatch.setenv("LIVEKIT_URL", "http://livekit:7880")
    d = callstate.LiveKitDispatcher("k", "s")
    d.dispatch("agent", "room", "{}")
    d.close()
    assert made[1] == ("http://livekit:7880", {})


def _list(lister):
    async def go():
        try:
            return await lister.list("room")
        finally:
            await lister.aclose()
    return asyncio.run(go())


def test_watcher_lister_trusts_the_stack_ca_over_https(with_client_dir, server, monkeypatch):
    from livekit import api
    from synapse.callstate.watcher import LiveKitRoomLister
    url = f"https://127.0.0.1:{server.ports['public']}"
    monkeypatch.setenv("LIVEKIT_URL", url)
    with pytest.raises(aiohttp.ClientConnectorCertificateError):  # what the live stack did: default context, private CA
        async def bare():
            lk = api.LiveKitAPI(url, "k", "s")
            try:
                await lk.room.list_participants(api.ListParticipantsRequest(room="room"))
            finally:
                await lk.aclose()
        asyncio.run(bare())
    with pytest.raises(api.TwirpError):  # connected and verified; the test server just has no LiveKit routes
        _list(LiveKitRoomLister("k", "s"))


def test_watcher_lister_and_dispatcher_share_the_session_rule(with_client_dir, monkeypatch):
    from livekit import api
    from synapse.callstate import watcher
    made = []

    class FakeAPI:
        def __init__(self, url, key, secret, **kw):
            made.append((url, kw))
            self.room = SimpleNamespace(list_participants=self._list)

        async def _list(self, req):
            if not made[-1][1]:  # plain http: no session
                return SimpleNamespace(participants=[])
            ctx = made[-1][1]["session"].connector._ssl  # the context the session verifies with: never False
            assert isinstance(ctx, ssl.SSLContext) and ctx.verify_mode == ssl.CERT_REQUIRED and ctx.check_hostname
            return SimpleNamespace(participants=[])

        async def aclose(self):
            pass
    monkeypatch.setattr(watcher.api, "LiveKitAPI", FakeAPI)
    monkeypatch.setenv("LIVEKIT_URL", "https://livekit:9980")
    lister = watcher.LiveKitRoomLister("k", "s")
    _list(lister)
    (_, kw), = made
    assert kw["session"].closed and kw["session"].timeout.total == 10 and lister._session is None
    monkeypatch.setenv("LIVEKIT_URL", "http://livekit:7880")
    _list(watcher.LiveKitRoomLister("k", "s"))
    assert made[1] == ("http://livekit:7880", {})


def test_verify_only_context_trusts_the_ca_and_presents_no_certificate(with_client_dir, server):
    ctx = clients.verify_only_context()
    assert ctx.verify_mode == ssl.CERT_REQUIRED and ctx.check_hostname
    ok = httpx.get(f"https://127.0.0.1:{server.ports['public']}/calls/x/state", verify=ctx, timeout=5)
    assert ok.status_code == 403  # connected and verified; the browser principal is not allowed this route
    with pytest.raises(httpx.HTTPError):  # the mTLS listener needs a certificate this context does not have
        httpx.get(f"https://127.0.0.1:{server.ports['internal']}/calls/x/state", verify=ctx, timeout=5)


# hop 7, 8: speech

def test_speech_client_is_built_for_https_only(with_client_dir):
    assert clients.openai_client("http://127.0.0.1:8711/v1") is None
    c = clients.openai_client("https://host.containers.internal:8711/v1")
    assert isinstance(c, openai.AsyncClient) and str(c.base_url) == "https://host.containers.internal:8711/v1/"
    assert c._client.timeout.read == 10.0


@pytest.mark.slow  # starts a live mTLS server
def test_speech_client_reaches_a_live_mtls_service(with_client_dir, server):
    c = clients.openai_client(f"https://127.0.0.1:{server.ports['internal']}/v1")
    assert asyncio.run(c._client.get(f"https://127.0.0.1:{server.ports['internal']}/calls/x/state")).json() == {"state": "verified"}


def test_build_session_gives_https_speech_services_their_own_client(with_client_dir, monkeypatch):
    from synapse.workers import agent
    monkeypatch.setenv("STT_URL", "https://stt:8711/v1")
    monkeypatch.setenv("TTS_URL", "https://tts:8712/v1")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "x")

    async def build():
        return agent.build_session(None, None)
    s = asyncio.run(build())
    t = getattr(s.tts, "_wrapped_tts", s.tts)  # the first-chunk StreamAdapter wraps it by default
    assert str(s.stt._client.base_url).startswith("https://stt:8711") and str(t._client.base_url).startswith("https://tts:8712")
    assert s.stt._client._client.timeout.read == 10.0 and t._client._client.timeout.read == 10.0  # ours, not the plugin's
    # the framework retries (agent.SPEECH_CONN); the SDK's default 2 would run up to 3 requests inside each attempt
    assert s.stt._client.max_retries == 0 and t._client.max_retries == 0
    monkeypatch.setenv("STT_URL", "http://stt:8711/v1")
    monkeypatch.setenv("TTS_URL", "http://tts:8712/v1")
    assert str(asyncio.run(build()).stt._client.base_url).startswith("http://stt:8711")


def test_warm_uses_the_rotating_transport_for_https(with_client_dir, monkeypatch, tmp_path):
    from synapse.workers import fixed_audio
    seen = {}
    real = httpx.Client

    class Spy(real):
        def __init__(self, **kw):
            seen.update(kw)
            super().__init__(**kw)
    monkeypatch.setattr(fixed_audio.httpx, "Client", Spy)
    monkeypatch.setenv(fixed_audio.DIR_SETTING, str(tmp_path / "fixed"))
    fixed_audio.warm("https://127.0.0.1:1/v1")  # nothing listens: the warm-up logs and stops
    assert isinstance(seen["transport"], RotatingTransport)
    seen.clear()
    fixed_audio.warm("http://127.0.0.1:1/v1")
    assert seen["transport"] is None


# hop 19: Anthropic, always explicit trust

def test_every_anthropic_client_has_explicit_trust():
    for p in scan(SYNAPSE, "*.py", 400):
        for m in re.finditer(r"AsyncAnthropic\((.*?)\)\s*[,.)\n]", p.read_text(), re.S):
            assert "http_client=" in m.group(1), p


def _async_kw(monkeypatch):
    seen = []
    monkeypatch.setattr(anthropic, "AsyncAnthropic", lambda **kw: seen.append(kw) or SimpleNamespace(
        messages=SimpleNamespace(create=lambda **k: None)))
    return seen


def test_the_session_llm_client_has_explicit_trust(pki, monkeypatch):
    from livekit.plugins import anthropic as plugin

    from synapse.workers import agent
    seen = _async_kw(monkeypatch)
    monkeypatch.setattr(plugin, "LLM", lambda **kw: SimpleNamespace(label="fake", **kw))  # make_livekit_llm names the entry by label
    monkeypatch.setenv("STT_URL", "http://stt/v1")
    monkeypatch.setenv("TTS_URL", "http://tts/v1")

    async def build():
        return agent.build_session(None, None)
    asyncio.run(build())
    assert isinstance(seen[0]["http_client"], anthropic.DefaultAsyncHttpxClient)


def test_the_summary_client_has_explicit_trust(pki, monkeypatch):
    from synapse.workers.common import save_call_memory
    seen = _async_kw(monkeypatch)

    class Memory:
        call_id = "c1"

        async def save(self, kind, text):
            pass

        async def recall(self, *a, **k):
            return []
    session = SimpleNamespace(history=SimpleNamespace(messages=lambda: [SimpleNamespace(role="user", text_content="hi")]))
    asyncio.run(save_call_memory(session, Memory()))
    assert seen and isinstance(seen[0]["http_client"], anthropic.DefaultAsyncHttpxClient)


def test_the_provider_factory_clients_have_explicit_trust(monkeypatch):
    from synapse.providers.config import load_config
    from synapse.providers.factory import make_async_sdk, make_sdk
    from synapse.providers.registry import Providers
    seen = {}
    monkeypatch.setattr(anthropic, "AsyncAnthropic", lambda **kw: (seen.setdefault("async", kw), SimpleNamespace(messages=object()))[1])
    monkeypatch.setattr(anthropic, "Anthropic", lambda **kw: (seen.setdefault("sync", kw), SimpleNamespace(messages=object()))[1])
    reg = Providers(load_config(), env={})
    make_async_sdk("summariser", registry=reg)
    make_sdk("eval.judge", registry=reg)
    assert isinstance(seen["async"]["http_client"], anthropic.DefaultAsyncHttpxClient)
    assert isinstance(seen["sync"]["http_client"], anthropic.DefaultHttpxClient)


# hop 14: tracing

def test_tracing_exporter_gets_the_client_certificate_for_https(with_client_dir, monkeypatch):
    from synapse import tracing
    seen = []
    monkeypatch.setattr(tracing, "OTLPSpanExporter", lambda **kw: seen.append(kw) or SimpleNamespace(
        export=None, shutdown=lambda: None, force_flush=lambda t=0: True))
    keys = {"LANGFUSE_PUBLIC_KEY": "pk", "LANGFUSE_SECRET_KEY": "sk"}
    folder = Path(__import__("os").environ["TLS_CLIENT_DIR"])
    tracing.make_provider("svc", env={**keys, "LANGFUSE_HOST": "https://langfuse:3443", "TLS_CLIENT_DIR": str(folder)})
    assert (seen[0]["certificate_file"], seen[0]["client_certificate_file"], seen[0]["client_key_file"]) == (
        str(folder / "ca.crt"), str(folder / "tls.crt"), str(folder / "tls.key"))
    tracing.make_provider("svc", env={**keys, "LANGFUSE_HOST": "http://langfuse:3000"})
    assert "certificate_file" not in seen[1]
    with pytest.raises(ValueError, match="TLS_CLIENT_DIR"):
        tracing.make_provider("svc", env={**keys, "LANGFUSE_HOST": "https://langfuse:3443"})


# the OpenAI-compatible adapters

def test_adapters_trust_public_cas_only_when_the_registry_says_the_data_leaves(monkeypatch):
    import httpx2

    from synapse.providers.config import ProvidersConfig
    from synapse.providers.factory import make_async_sdk, make_sdk
    from synapse.providers.registry import Providers

    def reg(url):
        return Providers(ProvidersConfig.model_validate({"default": "e", "providers": {"e": {
            "kind": "openai-compatible", "model": "m", "base_url": url}}}), env={})
    seen = []
    for name in ("Client", "AsyncClient"):
        real = getattr(httpx2, name)
        monkeypatch.setattr(real, "__init__", lambda self, *a, _i=real.__init__, _n=name, **kw: (seen.append((_n, kw)), _i(self, *a, **kw))[1])  # patch the class in place: the SDK isinstance-checks httpx2.Client
    remote, local = reg("https://llm.example.com/v1"), reg("http://127.0.0.1:9/v1")
    make_sdk("summariser", registry=remote)
    make_async_sdk("summariser", registry=remote)
    assert [n for n, kw in seen if isinstance(kw.get("verify"), ssl.SSLContext)] == ["Client", "AsyncClient"]
    seen.clear()
    make_sdk("summariser", registry=local)
    assert not [1 for n, kw in seen if "verify" in kw]  # a loopback model leaves the SDK's own client alone


# the switch on: every remaining http hop is refused (the message names the setting, never the URL)

SECRET_URL = "http://user:s3cret@host:1/v1"


def _refused(exc):
    assert "SYNAPSE_REQUIRE_TLS" in str(exc.value) and "s3cret" not in str(exc.value)


def test_livekit_http_is_refused_at_construction_under_the_switch(with_client_dir, monkeypatch):
    from synapse.callstate import app as callstate
    monkeypatch.setenv("LIVEKIT_URL", "http://user:s3cret@livekit:7880")
    callstate.LiveKitDispatcher("k", "s")  # switch off: the legacy path
    monkeypatch.setenv("SYNAPSE_REQUIRE_TLS", "1")
    with pytest.raises(ValueError) as e:
        callstate.LiveKitDispatcher("k", "s")
    _refused(e)
    monkeypatch.delenv("LIVEKIT_URL")  # the default is http too
    with pytest.raises(ValueError):
        callstate.LiveKitDispatcher("k", "s")
    monkeypatch.setenv("LIVEKIT_URL", "https://livekit:9980")
    callstate.LiveKitDispatcher("k", "s")


def test_tracing_http_host_is_refused_under_the_switch(with_client_dir, monkeypatch):
    from synapse import tracing
    monkeypatch.setattr(tracing, "OTLPSpanExporter", lambda **kw: SimpleNamespace(
        export=None, shutdown=lambda: None, force_flush=lambda t=0: True))
    env = {"LANGFUSE_PUBLIC_KEY": "pk", "LANGFUSE_SECRET_KEY": "sk", "LANGFUSE_HOST": "http://user:s3cret@langfuse:3000"}
    assert tracing.make_provider("svc", env=env) is not None  # off: legacy
    with pytest.raises(ValueError) as e:
        tracing.make_provider("svc", env={**env, "SYNAPSE_REQUIRE_TLS": "1"})
    _refused(e)
    assert tracing.make_provider("svc", env={**env, "SYNAPSE_REQUIRE_TLS": "1", "LANGFUSE_HOST": "https://langfuse:3443",
                                              "TLS_CLIENT_DIR": __import__("os").environ["TLS_CLIENT_DIR"]})


def test_speech_client_http_is_refused_under_the_switch(with_client_dir, monkeypatch):
    assert clients.openai_client(SECRET_URL) is None  # off: the plugin's own client
    monkeypatch.setenv("SYNAPSE_REQUIRE_TLS", "1")
    with pytest.raises(ValueError) as e:
        clients.openai_client(SECRET_URL)
    _refused(e)
    assert clients.openai_client("https://stt:8711/v1") is not None


def test_fixed_audio_http_is_refused_under_the_switch(with_client_dir, monkeypatch, tmp_path):
    from synapse.workers import fixed_audio
    monkeypatch.setenv(fixed_audio.DIR_SETTING, str(tmp_path / "fixed"))
    assert fixed_audio.warm("http://127.0.0.1:1/v1") == 0  # off: logs and stops, no raise
    fixed_audio.cached_tts(base_url="http://127.0.0.1:1/v1", api_key="local")
    monkeypatch.setenv("SYNAPSE_REQUIRE_TLS", "1")
    with pytest.raises(ValueError) as e:
        fixed_audio.warm(SECRET_URL)  # not swallowed by the warm-up's own error handling
    _refused(e)
    with pytest.raises(ValueError) as e:
        fixed_audio.cached_tts(base_url=SECRET_URL, api_key="local")
    _refused(e)


# hop 8 through a relay: the agent reaches Whisper by the relay's name, so the client checks the stt certificate for one of its
# own names (STT_SERVER_NAME). `localhost` stands for the relay: the stt certificate does not name it.

@pytest.fixture
def stt(pki):
    from synapse.tls.policies import STT
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

    @app.get("/v1/models")
    def models():
        return {"object": "list", "data": []}
    with LiveServer(app, [Listener("stt", "127.0.0.1", 0, pki / "stt-server", True)], STT, complete=False) as s:  # as serve_stt
        yield f"https://localhost:{s.ports['stt']}/v1"


@pytest.mark.slow  # starts a live mTLS server
def test_speech_client_checks_the_given_server_name_not_the_relays(with_client_dir, stt):
    with pytest.raises(openai.APIConnectionError):
        asyncio.run(clients.openai_client(stt).models.list())  # the relay's name is not on the certificate
    with pytest.raises(openai.APIConnectionError):
        asyncio.run(clients.openai_client(stt, server_name="callstate").models.list())  # a name the stt certificate does not have
    assert asyncio.run(clients.openai_client(stt, server_name="egress").models.list()).data == []


@pytest.mark.slow  # starts a live mTLS server
def test_the_stt_health_probe_checks_the_same_server_name(with_client_dir, stt, monkeypatch):
    from synapse.workers import faults
    monkeypatch.setenv("STT_URL", stt)
    monkeypatch.delenv("STT_SERVER_NAME", raising=False)
    with pytest.raises(httpx.ConnectError):
        faults.default_probes()["stt"]()
    monkeypatch.setenv("STT_SERVER_NAME", "egress")
    faults.default_probes()["stt"]()


def test_build_session_passes_the_stt_server_name(with_client_dir, monkeypatch):
    from synapse.workers import agent
    seen = []
    monkeypatch.setattr(agent, "openai_client", lambda url, **kw: seen.append((url, kw)))
    monkeypatch.setenv("STT_URL", "https://model-relay:8711/v1")
    monkeypatch.setenv("STT_SERVER_NAME", "egress")
    monkeypatch.setenv("TTS_URL", "http://tts:8712/v1")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "x")

    async def build():
        return agent.build_session(None, None)
    asyncio.run(build())
    assert ("https://model-relay:8711/v1", {"server_name": "egress"}) in seen


def test_the_grace_outlasts_the_longest_client_request():
    from synapse.console.transcribe_api import CONNECT, DEADLINE
    from synapse.tls.client import GRACE_SECONDS
    assert GRACE_SECONDS >= 3 * DEADLINE + CONNECT  # a request is bounded per phase (connect, write, read), not in total
