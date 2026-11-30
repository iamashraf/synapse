"""Per-agent client identities: the worker presents the active agent's certificate when SYNAPSE_AGENT_IDENTITIES=on."""
import asyncio
import logging
import shutil
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI

from synapse.tls import clients
from synapse.tls.asgi import Listener
from synapse.tls.client import AsyncRotatingTransport
from synapse.workers.common import CallStateClient, MemoryClient
from synapse.workers.knowledge import KnowledgeClient
from tests.tlsutil import NOW, LiveServer, make_pki

# call-state's table in miniature: each route admits one identity, so the certificate in use decides the answer
POLICY = {"GET /calls/{call_id}/state": frozenset({"agent-lost-card"}), "GET /calls/{call_id}/other": frozenset({"agent"})}


@pytest.fixture
def pki(tmp_path, monkeypatch):
    for n in ("TLS_CLIENT_DIR", "SYNAPSE_REQUIRE_TLS", "SYNAPSE_AGENT_IDENTITIES", "SYNAPSE_AGENT_TLS_BASE"):
        monkeypatch.delenv(n, raising=False)
    make_pki(tmp_path, NOW)
    live = tmp_path / "live"
    base = tmp_path / "clients"
    for ident in ("agent-front-door", "agent-lost-card", "agent-products-loans", "agent-general-help"):
        shutil.copytree(live / f"{ident}-client", base / ident)
    monkeypatch.setenv("TLS_CLIENT_DIR", str(live / "agent-client"))
    monkeypatch.setenv("SYNAPSE_AGENT_TLS_BASE", str(base))
    return live, base


@pytest.fixture
def on(pki, monkeypatch):
    monkeypatch.setenv("SYNAPSE_AGENT_IDENTITIES", "on")
    return pki


@pytest.fixture
def server(pki):
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

    @app.get("/calls/{call_id}/state")
    def state(call_id: str):
        return {"ok": 1}

    @app.get("/calls/{call_id}/other")
    def other(call_id: str):
        return {"ok": 1}
    live = pki[0]
    with LiveServer(app, [Listener("internal", "127.0.0.1", 0, live / "callstate-server", True)], POLICY) as s:
        yield s


def _status(c, path="state"):
    return asyncio.run(c._http.get(f"/calls/x/{path}")).status_code


def _run(c, fn):
    async def go():
        try:
            return await fn()
        finally:
            await c.aclose()
    return asyncio.run(go())


def test_off_uses_agent_exactly_as_before(pki, server):
    url = f"https://127.0.0.1:{server.ports['internal']}"
    for cls in (CallStateClient, MemoryClient, KnowledgeClient):
        assert isinstance(cls("c", "t", agent="lost_card", base_url=url)._http._transport, AsyncRotatingTransport)
    c = CallStateClient("c", "t", agent="lost_card", base_url=url)

    async def go():
        c.set_agent("front_door")
        return [(await c._http.get(f"/calls/x/{p}")).status_code for p in ("state", "other")]
    assert _run(c, go) == [403, 200]  # always the `agent` certificate, whoever is active


def test_on_identity_follows_set_agent(on, server):
    url = f"https://127.0.0.1:{server.ports['internal']}"
    c = CallStateClient("c", "t", agent="front_door", base_url=url)

    async def go():
        out = [(await c._http.get("/calls/x/state")).status_code]  # front door: refused on a lost-card-only route
        c.set_agent("lost_card")
        out.append((await c._http.get("/calls/x/state")).status_code)
        out.append((await c._http.get("/calls/x/other")).status_code)  # and `agent` is not a fallback
        c.set_agent("front_door")
        out.append((await c._http.get("/calls/x/state")).status_code)
        return out
    assert _run(c, go) == [403, 200, 403, 403]
    assert c._http.headers["X-Synapse-Agent"] == "front_door"  # the header still follows


def test_on_memory_and_knowledge_swap_too(on):
    for cls in (MemoryClient, KnowledgeClient):
        c = cls("c", "t", agent="front_door", base_url="https://h:1")
        t = c._http._transport
        assert isinstance(t, clients.AgentTransport) and t._name == "agent-front-door"
        c.set_agent("general_help")
        assert t._name == "agent-general-help"


def test_on_missing_cert_fails_closed_without_fallback(on, server):
    live, base = on
    shutil.rmtree(base / "agent-lost-card")
    c = CallStateClient("c", "t", agent="lost_card", base_url=f"https://127.0.0.1:{server.ports['internal']}")

    async def go():
        with pytest.raises(clients.AgentIdentityUnavailable) as e:
            await c._http.get("/calls/x/other")  # `agent` would be allowed here: it must not be used
        return str(e.value)
    msg = _run(c, go)
    assert "agent-lost-card" in msg and str(base) not in msg and "/" not in msg


def test_on_expired_cert_fails_closed(on, server):
    live, base = on
    shutil.rmtree(base / "agent-lost-card")
    shutil.copytree(live / "agent-expired-client", base / "agent-lost-card")
    c = CallStateClient("c", "t", agent="lost_card", base_url=f"https://127.0.0.1:{server.ports['internal']}")

    async def go():
        with pytest.raises(clients.AgentIdentityUnavailable):
            await c._http.get("/calls/x/other")
    _run(c, go)


def test_on_recovers_when_the_cert_appears_and_unknown_agent_is_refused(on, server):
    live, base = on
    saved = base / "agent-lost-card"
    hold = base.parent / "held"
    saved.rename(hold)
    c = CallStateClient("c", "t", agent="lost_card", base_url=f"https://127.0.0.1:{server.ports['internal']}")

    async def go():
        with pytest.raises(clients.AgentIdentityUnavailable):
            await c._http.get("/calls/x/state")
        hold.rename(saved)
        return (await c._http.get("/calls/x/state")).status_code
    assert _run(c, go) == 200
    with pytest.raises(ValueError):
        CallStateClient("c", "t", agent="nobody", base_url="https://h:1")


@pytest.mark.slow  # starts a live mTLS server and reloads it
def test_on_reload_still_works(on, server):
    live, base = on
    url = f"https://127.0.0.1:{server.ports['internal']}"
    c = CallStateClient("c", "t", agent="lost_card", base_url=url)

    async def go():
        assert (await c._http.get("/calls/x/state")).status_code == 200
        inner = c._http._transport._by["agent-lost-card"]
        tls = inner._tls
        tls.interval = 0
        v = tls.version
        (base / "agent-lost-card" / "tls.crt").write_bytes((live / "agent-lost-card-client" / "tls.crt").read_bytes() + b"\n")
        assert (await c._http.get("/calls/x/state")).status_code == 200
        return tls.version - v
    assert _run(c, go) == 1


def test_switch_value_is_validated(monkeypatch):
    monkeypatch.setenv("SYNAPSE_AGENT_IDENTITIES", "maybe")
    with pytest.raises(ValueError):
        clients.identities_on()


def test_on_plain_http_needs_no_cert(on):
    assert not isinstance(CallStateClient("c", "t", agent="lost_card", base_url="http://h:1")._http._transport, clients.AgentTransport)


def test_no_paths_or_key_material_in_logs(on, server, caplog):
    live, base = on
    shutil.rmtree(base / "agent-lost-card")
    c = CallStateClient("c", "t", agent="lost_card", base_url=f"https://127.0.0.1:{server.ports['internal']}")

    async def go():
        with caplog.at_level(logging.DEBUG):
            with pytest.raises(clients.AgentIdentityUnavailable):
                await c._http.get("/calls/x/state")
    _run(c, go)
    text = caplog.text + repr(c._http._transport)
    assert str(base) not in text and "PRIVATE KEY" not in text and "BEGIN" not in text


def test_tts_client_follows_the_agent(on):
    class Inner:
        _client = "old"
    t = Inner()
    clients.retarget_tts(t, "https://tts:1/v1", "lost_card")
    assert t._client != "old" and t._client is not None
    (Path(on[1]) / "agent-general-help" / "tls.key").unlink()
    clients.retarget_tts(t, "https://tts:1/v1", "general_help")
    assert t._client is None  # fails closed: no client, so no fall back to `agent`
