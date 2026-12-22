"""One rule for every outgoing hop: https always gets mutual TLS, plain http only until SYNAPSE_REQUIRE_TLS=1."""
import os
import ssl
from pathlib import Path


from synapse.serving import CLIENT_KEEPALIVE_S
from synapse.tls.client import AsyncRotatingTransport, ClientTls, RotatingTransport
from synapse.tls.switch import require_tls


def _check(url: str, env=os.environ) -> bool:
    """True for https. A plain http URL is refused once the switch is on; the message never carries the URL."""
    if url.startswith("https://"):
        return True
    if require_tls(env):
        raise ValueError("a plain http URL is refused because SYNAPSE_REQUIRE_TLS=1")
    return False


def sync_transport(url: str, peer: str | None = None, folder: Path | None = None) -> RotatingTransport | None:
    """`peer`: the one SPIFFE name the server must hold, as for async_transport. `folder`: present this identity instead of TLS_CLIENT_DIR's."""
    if not _check(url):
        return None
    return RotatingTransport(ClientTls(folder, peer=peer) if folder else ClientTls.from_env(peer))


def async_transport(url: str, peer: str | None = None) -> AsyncRotatingTransport | None:
    """`peer`: the one SPIFFE name the server must hold, besides a certificate the stack CA signed."""
    return AsyncRotatingTransport(ClientTls.from_env(peer)) if _check(url) else None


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


def sni_hook(server_name: str):
    """A request hook: httpcore checks the server's certificate against sni_hostname when it is set."""
    async def sni(request) -> None:
        request.extensions["sni_hostname"] = server_name
    return sni


def sni_hook_sync(server_name: str):
    """sni_hook for a synchronous client."""
    def sni(request) -> None:
        request.extensions["sni_hostname"] = server_name
    return sni


def openai_client(url: str, server_name: str | None = None):
    """The speech plugins' client for an https service (mutual TLS, built per session so a new call has the new
    certificate), or None for plain http.
    `server_name`: the name the server's certificate is checked for, when the URL names a TCP relay in front of it."""
    if not _check(url):
        return None
    import httpx2
    import openai

    return openai.AsyncClient(base_url=url, api_key="local", max_retries=0,
                              http_client=httpx2.AsyncClient(verify=ClientTls.from_env().context(), timeout=10.0, limits=httpx2.Limits(keepalive_expiry=CLIENT_KEEPALIVE_S),
                                                             event_hooks={"request": [sni_hook(server_name)]} if server_name else None))

