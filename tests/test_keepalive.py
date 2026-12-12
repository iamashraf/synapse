"""Client keep-alive outlives the gap between turns; the server's idle close stays above the client's."""
import ssl
from types import SimpleNamespace

import anthropic
import uvicorn

from synapse.serving import CLIENT_KEEPALIVE_S, SERVER_KEEPALIVE_S, server_config
from synapse.tls import clients
from synapse.tls.client import AsyncRotatingTransport, RotatingTransport


def _expiry(http_client) -> float:
    return http_client._transport._pool._keepalive_expiry


def test_server_closes_idle_connections_after_the_clients_do():
    assert SERVER_KEEPALIVE_S > CLIENT_KEEPALIVE_S >= 60
    assert server_config(uvicorn, "127.0.0.1", 0).timeout_keep_alive == SERVER_KEEPALIVE_S


def test_mtls_transports_keep_connections():
    ctx = ssl.create_default_context()
    assert AsyncRotatingTransport._make(ctx)._pool._keepalive_expiry == CLIENT_KEEPALIVE_S
    assert RotatingTransport._make(ctx)._pool._keepalive_expiry == CLIENT_KEEPALIVE_S


def test_anthropic_clients_keep_connections(monkeypatch):
    from synapse.providers.config import load_config
    from synapse.providers.factory import make_async_sdk, make_sdk
    from synapse.providers.registry import Providers
    seen = {}
    monkeypatch.setattr(anthropic, "AsyncAnthropic", lambda **kw: (seen.setdefault("async", kw), SimpleNamespace(messages=object()))[1])
    monkeypatch.setattr(anthropic, "Anthropic", lambda **kw: (seen.setdefault("sync", kw), SimpleNamespace(messages=object()))[1])
    reg = Providers(load_config(), env={})
    make_async_sdk("summariser", registry=reg)
    make_sdk("eval.judge", registry=reg)
    assert _expiry(seen["async"]["http_client"]) == CLIENT_KEEPALIVE_S
    assert _expiry(seen["sync"]["http_client"]) == CLIENT_KEEPALIVE_S


def test_speech_client_keeps_connections(monkeypatch):
    monkeypatch.setattr(clients.ClientTls, "from_env", classmethod(lambda cls: SimpleNamespace(context=ssl.create_default_context)))
    c = clients.openai_client("https://host.containers.internal:8711/v1")
    assert _expiry(c._client) == CLIENT_KEEPALIVE_S
