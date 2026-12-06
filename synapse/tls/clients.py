"""One rule for every outgoing hop: https always gets mutual TLS, plain http only until SYNAPSE_REQUIRE_TLS=1."""
import os
import ssl
from pathlib import Path

import httpx

from synapse.pki.spec import AGENT_IDENTITIES
from synapse.tls.client import AsyncRotatingTransport, ClientTls, RotatingTransport
from synapse.tls.switch import require_tls


def _check(url: str, env=os.environ) -> bool:
    """True for https. A plain http URL is refused once the switch is on; the message never carries the URL."""
    if url.startswith("https://"):
        return True
    if require_tls(env):
        raise ValueError("a plain http URL is refused because SYNAPSE_REQUIRE_TLS=1")
    return False


def sync_transport(url: str) -> RotatingTransport | None:
    return RotatingTransport(ClientTls.from_env()) if _check(url) else None


def async_transport(url: str) -> AsyncRotatingTransport | None:
    return AsyncRotatingTransport(ClientTls.from_env()) if _check(url) else None


def verify_only_context() -> ssl.SSLContext:
    """Trusts the local CA and presents no certificate: for LiveKit's proxy listener, which browsers share."""
    folder = os.environ.get("TLS_CLIENT_DIR")
    if not folder:
        raise ValueError("TLS_CLIENT_DIR is required")
    return ssl.create_default_context(cafile=str(Path(folder) / "ca.crt"))


def livekit_session(url: str):
    """The aiohttp session every LiveKit API call over https must use (aiohttp's default context does not trust the local CA),
    or None for plain http. Build it inside the running loop; the caller closes it (LiveKitAPI.aclose leaves a given session)."""
    if not _check(url):
        return None
    import aiohttp
    return aiohttp.ClientSession(connector=aiohttp.TCPConnector(ssl=verify_only_context()), timeout=aiohttp.ClientTimeout(total=10))


def openai_client(url: str, agent: str | None = None, server_name: str | None = None):
    """The speech plugins' client for an https service (mutual TLS, built per session so a new call has the new
    certificate), or None for plain http. With `agent` and SYNAPSE_AGENT_IDENTITIES=on it presents that agent's certificate.
    `server_name`: the name the server's certificate is checked for, when the URL names a TCP relay in front of it."""
    if not _check(url):
        return None
    import httpx2
    import openai
    tls = agent_tls(agent) if agent and identities_on() else ClientTls.from_env()

    async def sni(request) -> None:  # httpcore checks the certificate against sni_hostname when it is set
        request.extensions["sni_hostname"] = server_name
    return openai.AsyncClient(base_url=url, api_key="local", max_retries=0,
                              http_client=httpx2.AsyncClient(verify=tls.context(), timeout=10.0,
                                                             event_hooks={"request": [sni]} if server_name else None))


# Per-agent client identities. SYNAPSE_AGENT_IDENTITIES=off (default): every worker call presents TLS_CLIENT_DIR's `agent`
# certificate. on: each call presents the active agent's certificate from <SYNAPSE_AGENT_TLS_BASE>/<identity>, and a
# missing or expired one is an error, never a fall back to `agent`.
AGENT_TLS_BASE = "/run/synapse/tls/clients"


class AgentIdentityUnavailable(httpx.ConnectError):
    """The active agent's certificate cannot be used. A transport error, so callers handle it like an unreachable service."""


def identities_on(env=os.environ) -> bool:
    v = env.get("SYNAPSE_AGENT_IDENTITIES", "off").strip().lower()
    if v not in ("on", "off"):
        raise ValueError("SYNAPSE_AGENT_IDENTITIES must be on or off")
    return v == "on"


def agent_identity(label: str) -> str:
    name = "agent-" + label.replace("_", "-")
    if name not in AGENT_IDENTITIES:
        raise ValueError(f"no client identity for agent {label!r}")
    return name


def agent_tls(label: str, env=os.environ) -> ClientTls:
    name = agent_identity(label)
    try:
        return ClientTls(Path(env.get("SYNAPSE_AGENT_TLS_BASE", AGENT_TLS_BASE)) / name)
    except ValueError:
        raise AgentIdentityUnavailable(f"client certificate of {name} is missing or not valid") from None


class AgentTransport(httpx.AsyncBaseTransport):
    """One rotating transport per agent identity, built on first use; `select` picks the one later requests use."""

    def __init__(self, label: str) -> None:
        self._by: dict[str, AsyncRotatingTransport] = {}
        self.select(label)

    def select(self, label: str) -> None:
        self._name = agent_identity(label)
        self._label = label

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        t = self._by.get(self._name)
        if t is None:
            try:
                t = self._by[self._name] = AsyncRotatingTransport(agent_tls(self._label))
            except AgentIdentityUnavailable as e:
                raise AgentIdentityUnavailable(str(e), request=request) from None
        return await t.handle_async_request(request)

    async def aclose(self) -> None:
        for t in self._by.values():
            await t.aclose()


def agent_transport(url: str, label: str) -> httpx.AsyncBaseTransport | None:
    """The worker's transport for a service URL: the active agent's identity when switched on, else the process's."""
    if identities_on() and _check(url):
        return AgentTransport(label)
    return async_transport(url)


def select_agent(transport, label: str) -> None:
    if isinstance(transport, AgentTransport):
        transport.select(label)


def retarget_tts(tts, url: str, label: str) -> None:
    """Point the session's speech client at the active agent's certificate (a no-op when switched off or plain http). A
    certificate that cannot be used leaves no client at all, so synthesis fails like any speech outage."""
    inner = getattr(tts, "_wrapped_tts", tts)
    if not identities_on() or not _check(url) or not hasattr(inner, "_client"):
        return
    try:
        inner._client = openai_client(url, label)
    except AgentIdentityUnavailable:
        inner._client = None
