"""The one place a provider SDK object is built. SDKs are looked up as anthropic.X and openai.X at call time, so tests
can monkeypatch them."""
from collections.abc import Callable
from typing import Any

import anthropic
import httpx2
import openai

from synapse.providers.adapters import AsyncOpenAICompatSDK, OpenAICompatSDK
from synapse.providers.config import load_config
from synapse.providers.registry import Providers, Resolved
from synapse.providers.secrets import read_secret_file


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

    async def list_models(self):
        """The cheap reachability call (GET /models) through the same client; names only, not used for anything else."""
        if self.resolved.kind.startswith("anthropic"):
            return await self._inner.models.list(limit=1)
        return await self._inner.list_models()


def _anthropic_kwargs(r: Resolved, *, is_async: bool = True) -> dict:
    # the one added argument: a client whose error bodies are blanked where they arrive (_blank_error_body)
    kw: dict[str, Any] = {"http_client": (anthropic.DefaultAsyncHttpxClient if is_async else anthropic.DefaultHttpxClient)(
        event_hooks={"response": [_blank_error_body if is_async else _blank_error_body_sync]})}
    if r.kind == "anthropic-key":
        kw["api_key"] = read_secret_file(r.secret_file, entry=r.entry_name).reveal()
    if r.base_url:  # only anthropic-key can have one (the config refuses it for the login)
        kw["base_url"] = r.base_url
    if r.timeout_s is not None:
        kw["timeout"] = r.timeout_s
    if r.retries is not None:
        kw["max_retries"] = r.retries
    return kw  # anthropic-login passes no key: the SDK reads the login profile


def _build(r: Resolved, *, is_async: bool) -> BoundSDK:
    if r.kind.startswith("anthropic"):
        cls = anthropic.AsyncAnthropic if is_async else anthropic.Anthropic
        return BoundSDK(cls(**_anthropic_kwargs(r, is_async=is_async)), r)
    key = read_secret_file(r.secret_file, entry=r.entry_name) if r.secret_file else None
    return BoundSDK((AsyncOpenAICompatSDK if is_async else OpenAICompatSDK)(r, key), r)


def _registry(registry: Providers | None) -> Providers:
    return registry or Providers(load_config())


def make_sdk(role: str, *, agent: str | None = None, registry: Providers | None = None,
             entry: str | None = None) -> BoundSDK:
    """`entry` names an entry other than the role's own (regate grades an entry that is not serving yet)."""
    return _build(_registry(registry).resolve(role, agent, entry=entry), is_async=False)


def make_async_sdk(role: str, *, agent: str | None = None, registry: Providers | None = None) -> BoundSDK:
    return _build(_registry(registry).resolve(role, agent), is_async=True)


def make_client(role: str, *, budget_tokens: int, agent: str | None = None, registry: Providers | None = None):
    from synapse.evals.client import ClaudeClient  # lazy: the client imports this module
    return ClaudeClient(budget_tokens, sdk=make_sdk(role, agent=agent, registry=registry), role=role)



async def _blank_error_body(response) -> None:
    """A provider's error body can carry the request, which is the caller's speech, and livekit puts the error text in
    its logs, its spans and the exception it raises. The body is dropped where it arrives, so none of those has it."""
    if response.status_code >= 400:
        await response.aread()
        response._content = b"{}"  # shortcut: httpx keeps the body here; revisit if httpx2 renames it (a test checks)


def _blank_error_body_sync(response) -> None:
    if response.status_code >= 400:
        response.read()
        response._content = b"{}"  # same shortcut as _blank_error_body


def _openai_client(r: Resolved, key) -> "openai.AsyncClient":
    """What livekit's openai LLM builds for itself, with the error-body hook added (same pool limits, redirects)."""
    return openai.AsyncClient(
        api_key=key.reveal() if key else "local", base_url=r.base_url or "https://api.openai.com/v1", max_retries=r.retries or 0,
        http_client=httpx2.AsyncClient(
            timeout=httpx2.Timeout(r.timeout_s or 30.0, connect=r.connect_timeout_s), follow_redirects=True,
            limits=httpx2.Limits(max_connections=50, max_keepalive_connections=50, keepalive_expiry=120),
            event_hooks={"response": [_blank_error_body]}))


def _livekit_one(r: Resolved, caching: bool):
    """One LiveKit LLM for one entry. The SDK's own retries are off unless the role sets them: the framework retries."""
    from livekit.plugins import anthropic as lk_anthropic
    from livekit.plugins import openai as lk_openai
    if r.kind.startswith("anthropic"):
        kw = {"max_retries": 0, **_anthropic_kwargs(r)}
        key = kw.get("api_key", "unused-profile-auth")  # the plugin insists on a key string; the login profile is what is used
        extra = {"caching": "ephemeral"} if caching and r.capabilities.caching == "ephemeral" else {}
        return lk_anthropic.LLM(model=r.model, max_tokens=1024, client=anthropic.AsyncAnthropic(**kw), api_key=key, **extra)
    key = read_secret_file(r.secret_file, entry=r.entry_name) if r.secret_file else None
    compat = r.kind == "openai-compatible"
    return lk_openai.LLM(
        model=r.model, api_key=key.reveal() if key else "local", base_url=r.base_url or "https://api.openai.com/v1",
        timeout=httpx2.Timeout(r.timeout_s or 30.0, connect=r.connect_timeout_s), max_retries=r.retries or 0,
        client=_openai_client(r, key), _strict_tool_schema=not compat, **({"prompt_cache_breakpoints": False} if compat else {}))


def make_livekit_llm(role: str, *, agent: str | None = None, registry: Providers | None = None, caching: bool = False,
                     pinned: Callable[[], bool] = lambda: False):
    """The LLM an AgentSession uses for this role. With a fallback list it is a GuardedFallback."""
    reg = _registry(registry)
    r = reg.resolve(role, agent)
    primary = _livekit_one(r, caching)
    if not r.fallback:
        return primary
    from synapse.providers.fallback import GuardedFallback
    others = [reg.resolve(role, agent, entry=n) for n in r.fallback]
    return GuardedFallback([primary, *(_livekit_one(o, caching) for o in others)], names=[r.entry_name, *r.fallback],
                           role=r.role, attempt_timeout=r.timeout_s or 5.0, pinned=pinned)
