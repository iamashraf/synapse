"""The one place a provider SDK object is built. SDKs are looked up as anthropic.X and openai.X at call time, so tests
can monkeypatch them."""
from typing import Any

import anthropic
import httpx2

from synapse.providers.adapters import AsyncOpenAICompatSDK, OpenAICompatSDK
from synapse.providers.config import load_config
from synapse.providers.registry import Providers, Resolved
from synapse.providers.secrets import read_secret_file
from synapse.tls.files import public_context


class BoundSDK:
    """An SDK bound to one entry. The model id comes from the entry, never from the caller. Sync or async follows the
    SDK inside: create and count_tokens return what it returns, and close() likewise."""

    def __init__(self, inner: Any, resolved: Resolved):
        self._inner, self.resolved = inner, resolved
        self.messages = self
        # the Anthropic endpoint counts; every other kind is counted by a real one-token request (ruling 5)
        self.count_method = "api" if resolved.kind.startswith("anthropic") else "probe"

    def create(self, **kw):
        return self._inner.messages.create(**{**kw, "model": self.resolved.model})

    def count_tokens(self, **kw):
        return self._inner.messages.count_tokens(**{**kw, "model": self.resolved.model})

    def close(self):
        return self._inner.close()


def _anthropic_kwargs(r: Resolved) -> dict:
    kw: dict[str, Any] = {}
    if r.kind == "anthropic-key":
        kw["api_key"] = read_secret_file(r.secret_file, entry=r.entry_name).reveal()
        kw["base_url"] = r.base_url or "https://api.anthropic.com"  # never the environment's
    if r.timeout_s is not None:
        kw["timeout"] = r.timeout_s
    if r.retries is not None:
        kw["max_retries"] = r.retries
    return kw  # anthropic-login passes no key: the SDK reads the login profile


def _build(r: Resolved, *, is_async: bool) -> BoundSDK:
    if r.kind.startswith("anthropic"):
        cls, http = ((anthropic.AsyncAnthropic, anthropic.DefaultAsyncHttpxClient) if is_async
                     else (anthropic.Anthropic, anthropic.DefaultHttpxClient))
        return BoundSDK(cls(**_anthropic_kwargs(r), http_client=http(verify=public_context())), r)
    key = read_secret_file(r.secret_file, entry=r.entry_name) if r.secret_file else None
    http = None
    if r.data_leaves_machine:  # a remote model: public CAs only, as for Anthropic. A loopback one keeps the SDK's client
        http = (httpx2.AsyncClient if is_async else httpx2.Client)(verify=public_context())
    return BoundSDK((AsyncOpenAICompatSDK if is_async else OpenAICompatSDK)(r, key, http_client=http), r)


def _registry(registry: Providers | None) -> Providers:
    return registry or Providers(load_config())


def _resolve(reg: Providers, role: str, agent: str | None) -> Resolved:
    """Every client is built from this: an entry on Anthropic is refused while ANTHROPIC_BASE_URL points elsewhere."""
    r = reg.resolve(role, agent)
    reg.require_clean_anthropic_env(r)
    return r


def checked_anthropic_env(role: str) -> None:
    """For code that builds an Anthropic client itself: call it first, so a redirected ANTHROPIC_BASE_URL is refused."""
    _resolve(_registry(None), role, None)


def refuse_foreign_anthropic_base_url() -> None:
    """Worker start-up: refuse a redirected ANTHROPIC_BASE_URL once, before any call, for both roles that use Claude."""
    for role in ("voice", "summariser"):
        checked_anthropic_env(role)


def make_sdk(role: str, *, agent: str | None = None, registry: Providers | None = None) -> BoundSDK:
    return _build(_resolve(_registry(registry), role, agent), is_async=False)


def make_async_sdk(role: str, *, agent: str | None = None, registry: Providers | None = None) -> BoundSDK:
    return _build(_resolve(_registry(registry), role, agent), is_async=True)


def make_client(role: str, *, budget_tokens: int, agent: str | None = None, registry: Providers | None = None):
    from synapse.evals.client import ClaudeClient  # lazy: the client imports this module
    return ClaudeClient(budget_tokens, sdk=make_sdk(role, agent=agent, registry=registry), role=role)

