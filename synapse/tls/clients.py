"""One rule for every outgoing hop: https always gets mutual TLS, plain http only until SYNAPSE_REQUIRE_TLS=1."""
import os
import ssl
from pathlib import Path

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


def openai_client(url: str):
    """The speech plugins' client for an https service (mutual TLS, built per session so a new call has the new
    certificate), or None for plain http."""
    if not _check(url):
        return None
    import httpx2
    import openai
    return openai.AsyncClient(base_url=url, api_key="local",
                              http_client=httpx2.AsyncClient(verify=ClientTls.from_env().context(), timeout=10.0))
