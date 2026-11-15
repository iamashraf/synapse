"""The one place a provider SDK object is built. SDKs are looked up as anthropic.X and openai.X at call time, so tests
can monkeypatch them."""
import json
import re
from collections.abc import Callable
from typing import Any

import anthropic
import httpx2
import openai
from livekit.agents import APIConnectionError, APIError, APIStatusError, APITimeoutError
from livekit.agents.llm import LLM

from synapse.providers.adapters import AsyncOpenAICompatSDK, OpenAICompatSDK
from synapse.providers.config import load_config
from synapse.providers.registry import ANTHROPIC_URL, Providers, Resolved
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

    async def list_models(self):
        """The cheap reachability call (GET /models) through the same client; names only, not used for anything else."""
        if self.resolved.kind.startswith("anthropic"):
            return await self._inner.models.list(limit=1)
        return await self._inner.list_models()


def _anthropic_kwargs(r: Resolved, *, is_async: bool = True) -> dict:
    # the one added argument: a client whose error bodies are blanked where they arrive (_blank_error_body)
    kw: dict[str, Any] = {"http_client": (anthropic.DefaultAsyncHttpxClient if is_async else anthropic.DefaultHttpxClient)(
        verify=public_context(),  # public CAs only (the security carrier's rule)
        follow_redirects=False,  # a gateway's 307 would re-send the key and the speech to another origin
        event_hooks={"response": [_blank_error_body if is_async else _blank_error_body_sync]})}
    if r.kind == "anthropic-key":
        kw["api_key"] = read_secret_file(r.secret_file, entry=r.entry_name).reveal()
    if r.kind == "anthropic-key":  # never None: the SDK would read ANTHROPIC_BASE_URL (the config refuses a base_url on the login)
        kw["base_url"] = r.base_url or ANTHROPIC_URL
    if r.timeout_s is not None:
        kw["timeout"] = r.timeout_s
    if r.retries is not None:
        kw["max_retries"] = r.retries
    return kw  # anthropic-login passes no key: the SDK reads the login profile


class _RequestDefaults:
    """The client's `messages` resource with the role's thinking and effort added to every create and stream request
    the caller did not set them on. A proxy, not an httpx hook: the SDK still builds, streams and parses the request
    itself, so its streaming and error classes are untouched (a hook would have to rewrite the body and its length)."""

    def __init__(self, inner: Any, defaults: dict):
        self._inner, self._defaults = inner, defaults

    def create(self, **kw):
        return self._inner.create(**{**self._defaults, **kw})

    def stream(self, **kw):
        return self._inner.stream(**{**self._defaults, **kw})

    def __getattr__(self, name):
        return getattr(self._inner, name)


def _with_role_settings(client: Any, r: Resolved) -> Any:
    """The client unchanged unless the role sets thinking or effort."""
    d: dict[str, Any] = {}
    if r.thinking == "disabled":
        d["thinking"] = {"type": "disabled"}
    if r.effort:
        d["output_config"] = {"effort": r.effort}
    if d:
        client.messages = _RequestDefaults(client.messages, d)  # messages is a cached_property: an instance value wins
    return client


def _build(r: Resolved, *, is_async: bool) -> BoundSDK:
    if r.kind.startswith("anthropic"):
        cls = anthropic.AsyncAnthropic if is_async else anthropic.Anthropic
        return BoundSDK(_with_role_settings(cls(**_anthropic_kwargs(r, is_async=is_async)), r), r)
    key = read_secret_file(r.secret_file, entry=r.entry_name) if r.secret_file else None
    http = None
    if r.data_leaves_machine:  # a remote model: public CAs only, as for Anthropic. A loopback one keeps the SDK's client
        http = (httpx2.AsyncClient if is_async else httpx2.Client)(verify=public_context())
    return BoundSDK((AsyncOpenAICompatSDK if is_async else OpenAICompatSDK)(r, key, http_client=http), r)


def _registry(registry: Providers | None) -> Providers:
    return registry or Providers(load_config())


def _resolve(reg: Providers, role: str, agent: str | None, entry: str | None = None) -> Resolved:
    """Every client is built from this: an entry on Anthropic is refused while ANTHROPIC_BASE_URL points elsewhere."""
    r = reg.resolve(role, agent, entry=entry)
    reg.require_clean_anthropic_env(r)
    return r


def checked_anthropic_env(role: str) -> None:
    """For code that builds an Anthropic client itself: call it first, so a redirected ANTHROPIC_BASE_URL is refused."""
    _resolve(_registry(None), role, None)


def refuse_foreign_anthropic_base_url() -> None:
    """Worker start-up: refuse a redirected ANTHROPIC_BASE_URL once, before any call, for both roles that use Claude."""
    for role in ("voice", "summariser"):
        checked_anthropic_env(role)


def make_sdk(role: str, *, agent: str | None = None, registry: Providers | None = None,
             entry: str | None = None) -> BoundSDK:
    """`entry` names an entry other than the role's own (regate grades an entry that is not serving yet)."""
    return _build(_resolve(_registry(registry), role, agent, entry), is_async=False)


def make_async_sdk(role: str, *, agent: str | None = None, registry: Providers | None = None) -> BoundSDK:
    return _build(_resolve(_registry(registry), role, agent), is_async=True)


def make_client(role: str, *, budget_tokens: int, agent: str | None = None, registry: Providers | None = None):
    from synapse.evals.client import ClaudeClient  # lazy: the client imports this module
    return ClaudeClient(budget_tokens, sdk=make_sdk(role, agent=agent, registry=registry), role=role)



_ERROR_TYPES = frozenset({"invalid_request_error", "authentication_error", "billing_error", "permission_error", "not_found_error",
                          "request_too_large", "rate_limit_error", "timeout_error", "api_error", "overloaded_error"})
_REQ_ID = re.compile(r"req_[A-Za-z0-9]{8,64}")
_MODEL = re.compile(r"[A-Za-z0-9._-]{1,64}")


def _error_facts(response) -> dict:
    """The only parts of a provider error that may be logged, read BEFORE the body is blanked: error.type from a fixed
    list (anything else is 'other'), the request-id header if it is exactly req_ plus 8 to 64 letters or digits, and
    the request's model if it looks like a model id. Each is checked whole (fullmatch), never a piece of text."""
    facts: dict = {}
    try:
        err = (json.loads(response.content).get("error") or {}).get("type")
    except Exception:  # not JSON, not a dict: no type
        err = None
    if err is not None:
        facts["type"] = err if isinstance(err, str) and err in _ERROR_TYPES else "other"
    if _REQ_ID.fullmatch(rid := response.headers.get("request-id", "")):
        facts["req_id"] = rid
    try:
        model = json.loads(response.request.content).get("model")
    except Exception:  # no readable request body: no model
        model = None
    if isinstance(model, str) and _MODEL.fullmatch(model):
        facts["model"] = model
    return facts


async def _blank_error_body(response) -> None:
    """A provider's error body can carry the request, which is the caller's speech, and livekit puts the error text in
    its logs, its spans and the exception it raises. The body is dropped where it arrives, so none of those has it.
    A 3xx counts too: a redirect is not followed, but its body would be in the error. What may be logged is taken first
    (`_error_facts`) and kept on the response for `_scrubbed`."""
    if response.status_code >= 300:
        await response.aread()
        response.extensions["synapse_facts"] = _error_facts(response)
        response._content = b"{}"  # shortcut: httpx keeps the body here; revisit if httpx2 renames it (a test checks)


def _blank_error_body_sync(response) -> None:
    if response.status_code >= 300:
        response.read()
        response.extensions["synapse_facts"] = _error_facts(response)
        response._content = b"{}"  # same shortcut as _blank_error_body


def _scrubbed(e: Exception) -> Exception | None:
    """Our own error for one a provider SDK or a livekit plugin raised: class and status only, no text. A provider can
    send an error inside a 200 streaming reply (an SSE error event), which no response hook sees; the SDK puts that
    text in its exception and livekit prints the exception's cause. None for any other exception."""
    if not isinstance(e, (APIError, openai.APIError, anthropic.APIError)):
        return None
    root = e.__cause__ or e
    status = getattr(e, "status_code", None) or getattr(root, "status_code", None)
    retryable = getattr(e, "retryable", True)
    text = f"provider error: {type(root).__name__}" + (f" [status {status}]" if status is not None else "")
    facts = getattr(getattr(root, "response", None), "extensions", {}).get("synapse_facts", {})
    if isinstance(e, APITimeoutError):
        clean = APITimeoutError(text, retryable=retryable)
    elif isinstance(e, APIStatusError) or isinstance(status, int):
        clean = APIStatusError(text, status_code=status if isinstance(status, int) else -1, retryable=retryable)
    else:
        clean = APIConnectionError(text, retryable=retryable)
    clean.facts = facts  # the allow-list only (see _error_facts): what base.py logs
    return clean


def _safe_errors(model):
    """The model with every stream it opens raising `_scrubbed` errors, `from None`. Done on the stream's own run, so
    the retry log line, the span and the exception livekit raises all see the scrubbed one."""
    if not isinstance(model, LLM):
        return model
    chat = model.chat

    def safe_chat(*a, **kw):
        stream = chat(*a, **kw)
        run = stream._run

        async def _run():
            clean = None
            try:
                return await run()
            except Exception as e:
                if (clean := _scrubbed(e)) is None:
                    raise
            raise clean  # outside the except block: nothing is left as __context__
        stream._run = _run
        return stream
    model.chat = safe_chat
    return model


def _openai_client(r: Resolved, key) -> "openai.AsyncClient":
    """What livekit's openai LLM builds for itself, with the error-body hook added (same pool limits; redirects off)."""
    return openai.AsyncClient(
        api_key=key.reveal() if key else "local", base_url=r.base_url or "https://api.openai.com/v1", max_retries=r.retries or 0,
        http_client=httpx2.AsyncClient(
            timeout=httpx2.Timeout(r.timeout_s or 30.0, connect=r.connect_timeout_s), follow_redirects=False,
            **({"verify": public_context()} if r.data_leaves_machine else {}),  # a remote model: public CAs only
            limits=httpx2.Limits(max_connections=50, max_keepalive_connections=50, keepalive_expiry=120),
            event_hooks={"response": [_blank_error_body]}))


def _livekit_one(r: Resolved, caching: bool):
    """One LiveKit LLM for one entry. The SDK's own retries are off unless the role sets them: the framework retries."""
    from livekit.plugins import anthropic as lk_anthropic
    from livekit.plugins import openai as lk_openai
    if r.kind.startswith("anthropic"):
        # the plugin ends a request on a user turn only for claude-sonnet-4-6 / claude-opus-4-6; newer models reject a trailing assistant
        # turn (prefill) with a 400, and older ones only allow it, which nothing here uses. So: every Claude model.
        from livekit.plugins.anthropic import llm as lk_anthropic_llm
        lk_anthropic_llm._model_disables_prefill = lambda model: True  # a test sends a real request through the plugin, so a rename shows
        kw = {"max_retries": 0, **_anthropic_kwargs(r)}
        key = kw.get("api_key", "unused-profile-auth")  # the plugin insists on a key string; the login profile is what is used
        extra = {"caching": "ephemeral"} if caching and r.capabilities.caching == "ephemeral" else {}
        return _safe_errors(lk_anthropic.LLM(model=r.model, max_tokens=1024, client=_with_role_settings(anthropic.AsyncAnthropic(http_client=kw.pop("http_client"), **kw), r), api_key=key, **extra))
    key = read_secret_file(r.secret_file, entry=r.entry_name) if r.secret_file else None
    compat = r.kind == "openai-compatible"
    return _safe_errors(lk_openai.LLM(
        model=r.model, api_key=key.reveal() if key else "local", base_url=r.base_url or "https://api.openai.com/v1",
        timeout=httpx2.Timeout(r.timeout_s or 30.0, connect=r.connect_timeout_s), max_retries=r.retries or 0,
        client=_openai_client(r, key), _strict_tool_schema=not compat, **({"prompt_cache_breakpoints": False} if compat else {})))


def make_livekit_llm(role: str, *, agent: str | None = None, registry: Providers | None = None, caching: bool | None = None,
                     pinned: Callable[[], bool] = lambda: False):
    """The LLM an AgentSession uses for this role. With a fallback list it is a GuardedFallback."""
    reg = _registry(registry)
    r = _resolve(reg, role, agent)
    caching = r.caching if caching is None else caching  # the role's setting unless the caller says
    primary = _livekit_one(r, caching)
    if not r.fallback:
        return primary
    from synapse.providers.fallback import GuardedFallback
    others = [_resolve(reg, role, agent, n) for n in r.fallback]
    return GuardedFallback([primary, *(_livekit_one(o, caching) for o in others)], names=[r.entry_name, *r.fallback],
                           role=r.role, attempt_timeout=r.timeout_s or 5.0, pinned=pinned)
