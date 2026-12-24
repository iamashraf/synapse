"""The one place a provider SDK object is built. SDKs are looked up as anthropic.X and openai.X at call time, so tests
can monkeypatch them."""
import asyncio
import hashlib
import inspect
import json
import logging
import re
import time
from collections.abc import Callable
from typing import Any

import anthropic
import httpx2
import openai
from livekit.agents import APIConnectionError, APIError, APIStatusError, APITimeoutError
from livekit.agents.llm import LLM

from synapse.providers.adapters import AsyncOpenAICompatSDK, OpenAICompatSDK
from synapse.providers.config import load_config
from synapse.providers.registry import ANTHROPIC_URL, Providers, Resolved, price_for
from synapse.providers.secrets import read_secret_file
from synapse.serving import CLIENT_KEEPALIVE_S
from synapse.tls.files import public_context

log = logging.getLogger("synapse.providers")


_SENT_ERRORS = (asyncio.CancelledError, TimeoutError, anthropic.APITimeoutError, openai.APITimeoutError)


class BoundSDK:
    """An SDK bound to one entry. The model id comes from the entry, never from the caller. Sync or async follows the
    SDK inside: create and count_tokens return what it returns, and close() likewise."""

    def __init__(self, inner: Any, resolved: Resolved):
        self._inner, self.resolved = inner, resolved
        self.messages = self
        # the Anthropic endpoint counts; every other kind is counted by a real one-token request
        self.count_method = "api" if resolved.kind.startswith("anthropic") else "probe"

    def create(self, **kw):
        """The Meter: every request through an SDK emits one UsageEvent, whatever the caller does with the reply. A request
        on a capped budget (usage_store) is reserved first, so BudgetExceeded refuses it before anything is sent."""
        kw = {**_one_tool_auto(kw, self.resolved), "model": self.resolved.model}
        from synapse import usage_store  # lazy: usage_store imports usage, which imports the eval client, which imports this module
        gate = usage_store.ledger().gate(self.resolved, kw)
        started = time.perf_counter()
        try:
            reply = self._inner.messages.create(**kw)
        except BaseException as e:
            self._meter(kw, None, started, "error", gate, e)
            raise
        return self._metered(reply, kw, started, gate) if inspect.isawaitable(reply) else self._meter(kw, reply, started, gate=gate)

    async def _metered(self, pending, kw: dict, started: float, gate):
        try:
            reply = await pending
        except BaseException as e:  # a timeout's cancel counts too: the request was sent
            self._meter(kw, None, started, "error", gate, e)
            raise
        return self._meter(kw, reply, started, gate=gate)

    def _meter(self, kw: dict, reply: Any, started: float, outcome: str = "ok", gate=None, exc: BaseException | None = None):
        """Emit the event, settle the budget hold and give the reply back. Never raises: a metering fault must not fail the
        request. A timeout or cancel after sending counts at the estimate (the provider may still bill it); any other
        error releases the hold."""
        from synapse import otel, usage  # lazy: usage imports the eval client, which imports this module
        sent = gate is not None and isinstance(exc, _SENT_ERRORS)
        micro = None
        try:
            r, seconds = self.resolved, time.perf_counter() - started
            u = getattr(reply, "usage", None)
            if outcome == "ok" and (u is None or getattr(u, "estimated", False)):
                outcome = "estimated"
            g = lambda k: (getattr(u, k, 0) or 0) if outcome != "error" else 0  # noqa: E731
            fresh, cr, cw, out = g("input_tokens"), g("cache_read_input_tokens"), g("cache_creation_input_tokens"), g("output_tokens")
            if sent:
                outcome, fresh, out = "estimated", gate.est[0], gate.est[1]
            ev = usage.event_of(
                role=r.role, entry=r.entry_name, model=r.model, kind=r.kind, input=fresh, cache_read=cr, cache_write=cw,
                output=out, seconds=seconds, outcome=outcome,
                tool_use=any(getattr(b, "type", None) == "tool_use" for b in getattr(reply, "content", None) or ()),
                prefix_sha=_prefix_sha(kw) if r.capabilities.caching == "ephemeral" else None)
            micro = ev.cost_micro if outcome in ("ok", "estimated") and ev.cost_micro is not None else None
            usage.emit(ev)
            if outcome == "ok":
                otel.genai(r.model, fresh + cr + cw, out, seconds, cache_read=cr, cache_write=cw, role=r.role)
        except Exception as e:  # the type only
            log.warning("usage not metered: %s", type(e).__name__)
        if gate is not None:
            # a reply without exact usage counts at the estimate, never at zero
            if exc is not None and not sent:
                gate.release()
            else:
                gate.settle(micro if outcome == "ok" and micro is not None else gate.est[2])
        return reply

    def batch_params(self, kw):
        """What create would send, for a batch item."""
        return {**_one_tool_auto(kw, self.resolved), "model": self.resolved.model}

    @property
    def batches(self):
        return self._inner.messages.batches

    def count_tokens(self, **kw):
        return self._inner.messages.count_tokens(**{**kw, "model": self.resolved.model})

    def close(self):
        return self._inner.close()

    async def list_models(self):
        """The cheap reachability call (GET /models) through the same client; names only, not used for anything else."""
        if self.resolved.kind.startswith("anthropic"):
            return await self._inner.models.list(limit=1)
        return await self._inner.list_models()


async def warm_prefix(model: Any, system: str, tools: list) -> Any:
    """One max_tokens 1 request that writes the provider's cache for an agent's fixed prefix: its system text (cut at
    CALLER_SECTION by the proxy, as for a real request) and its tools. It goes through the model's own client, so the proxy
    marks it exactly as a real request, and the reply is metered as one usage event. Returns the reply, or None for a model
    with no ephemeral caching. No caller text is sent."""
    from livekit.agents import llm as lk_llm
    from livekit.plugins import anthropic as lk_anthropic
    from synapse import usage  # lazy: usage imports the eval client, which imports this module
    one = getattr(model, "_llm_instances", [model])[0]  # a fallback list: its primary, which answers an unpinned call
    if not isinstance(one, lk_anthropic.LLM) or not getattr(one._client.messages, "_static", False):
        return None
    schemas = lk_llm.ToolContext(tools).parse_function_tools("anthropic", strict=one._opts.strict_tool_schema)
    started = time.perf_counter()
    reply = await one._client.messages.create(model=one.model, max_tokens=1, system=system, messages=[{"role": "user", "content": "."}],
                                              **({"tools": schemas} if schemas else {}))
    g = lambda k: getattr(reply.usage, k, 0) or 0  # noqa: E731
    usage.emit(usage.event_of(role="voice", entry=one.synapse_entries.get(one.label, ""), model=one.model, kind="livekit",
                              input=g("input_tokens"), cache_read=g("cache_read_input_tokens"), cache_write=g("cache_creation_input_tokens"),
                              output=g("output_tokens"), seconds=time.perf_counter() - started))
    return reply


def _prefix_sha(kw: dict) -> str | None:
    """A short hash of what the provider caches: the system up to CALLER_SECTION, and the tools. Equal hashes are the same
    cached prefix, so a per-prefix hit rate can be read without storing the text."""
    system, tools = kw.get("system"), kw.get("tools")
    if not system and not tools:
        return None
    fixed = []
    for text in ([system] if isinstance(system, str) else [b.get("text", "") for b in system or ()]):
        fixed.append(text.split(CALLER_SECTION, 1)[0])
        if CALLER_SECTION in text:
            break
    return hashlib.sha256(json.dumps([fixed, tools], sort_keys=True, default=str).encode()).hexdigest()[:16]


def voice_prefix_sha(instructions: str, tool_ids: list[str]) -> str | None:
    """The voice agent's cached prefix as a hash, for the usage rows: its instructions up to the caller section, and its tools.
    None when both are empty. It covers the agent's tools, which on a flow step can be wider than the tools sent that turn."""
    return _prefix_sha({"system": instructions, "tools": sorted(tool_ids)})


def _one_tool_auto(kw: dict, r: Resolved) -> dict:
    """forced_tool_via "auto": a forced tool goes as that one tool with tool_choice auto (a model that refuses a forced
    choice). The caller still checks for exactly one call of it, so a reply without one is refused, never taken."""
    tc = kw.get("tool_choice")
    if r.forced_tool_via != "auto" or not tc or tc.get("type") not in ("tool", "any"):
        return kw
    tools = kw.get("tools") or []
    if tc["type"] == "any" and len(tools) != 1:
        raise ValueError("tool_choice any with several tools cannot be sent as one tool with choice auto")
    name = tc.get("name") or tools[0]["name"]
    return {**kw, "tools": [t for t in tools if t["name"] == name], "tool_choice": {"type": "auto"}}


def _register_price(r: Resolved) -> None:
    """A configured price (prices = "free" or a table) reaches the usage ledger, so a local model is priced at zero, not
    unpriced. "builtin" registers nothing: the ledger's own table holds those rows."""
    if (p := price_for(r)) is not None:
        from synapse.usage import register_price  # lazy: usage imports the eval client, which imports this module
        register_price(r.model, p)


def _anthropic_kwargs(r: Resolved, *, is_async: bool = True) -> dict:
    # the one added argument: a client whose error bodies are blanked where they arrive (_blank_error_body)
    kw: dict[str, Any] = {"http_client": (anthropic.DefaultAsyncHttpxClient if is_async else anthropic.DefaultHttpxClient)(
        verify=public_context(),  # public CAs only (the security carrier's rule)
        limits=httpx2.Limits(max_connections=1000, max_keepalive_connections=100, keepalive_expiry=CLIENT_KEEPALIVE_S),  # SDK defaults plus the expiry
        follow_redirects=False,  # a gateway's 307 would re-send the key and the speech to another origin
        event_hooks={"response": [_blank_error_body if is_async else _blank_error_body_sync]})}
    if r.kind == "anthropic-key":
        kw["api_key"] = read_secret_file(r.secret_file, entry=r.entry_name).reveal()
        # never None: the SDK would read ANTHROPIC_BASE_URL (the config refuses a base_url on the login)
        kw["base_url"] = r.base_url or ANTHROPIC_URL
    if r.timeout_s is not None:
        kw["timeout"] = r.timeout_s
    if r.retries is not None:
        kw["max_retries"] = r.retries
    return kw  # anthropic-login passes no key: the SDK reads the login profile


_CC = {"type": "ephemeral"}
# The agent puts everything about one caller (the verification note, the card list) after this line in its instructions.
# The livekit plugin merges the library's separate "dynamic" system message into one block, so the line is the boundary.
CALLER_SECTION = "\n\n=== About this caller ===\n\n"
_GUARD = "role settings are on for this client, so this path would skip them; use messages.create or messages.stream"


def _refuse(*_a, **_k):
    raise RuntimeError(_GUARD)


def _cached_system(blocks: list[dict]) -> list[dict]:
    """The fixed part of the system is marked. A block holding CALLER_SECTION is split at its first one: the text before
    it is marked (nothing is marked when that is empty: no empty text block is sent), the section and everything after
    stay outside the cache and never carry a cache_control, even one the input block had. The caller's text cannot move
    the split: the agent's own marker comes first. With no section, the last block is marked."""
    blocks = [{k: v for k, v in b.items() if k != "cache_control"} for b in blocks]  # only this proxy marks
    for i, b in enumerate(blocks):
        if CALLER_SECTION in (text := b.get("text", "")):
            fixed, caller = text.split(CALLER_SECTION, 1)
            return [*blocks[:i], *([{**b, "text": fixed, "cache_control": _CC}] if fixed else []),
                    {**b, "text": CALLER_SECTION + caller}, *blocks[i + 1:]]
    return [*blocks[:-1], {**blocks[-1], "cache_control": _CC}]


def _strip_cc(b: Any) -> Any:
    """A copy of a message content block without cache_control, also in a tool_result's nested content. Never in place."""
    if not isinstance(b, dict):
        return b
    out = {k: v for k, v in b.items() if k != "cache_control"}
    if isinstance(out.get("content"), list):
        out["content"] = [_strip_cc(c) for c in out["content"]]
    return out


def _history_marked(messages: list[dict]) -> list[dict]:
    """The last block of the last assistant message marked: the newest part of the history the next request sends
    unchanged. The caller's newest line (and a note for this request only) comes after it. A cache entry is invalidated
    once by anything that changes what comes before it: the caller section (a tier change), the step's
    tools, and a context compaction, which rewrites the history (the next request writes the cache again)."""
    for i in range(len(messages) - 1, -1, -1):
        m = messages[i]
        c = [{"type": "text", "text": m["content"]}] if isinstance(m.get("content"), str) else m.get("content")
        if m.get("role") == "assistant" and c:
            return [*messages[:i], {**m, "content": [*c[:-1], {**c[-1], "cache_control": _CC}]}, *messages[i + 1:]]
    return messages


def _turns_marked(messages: list[dict]) -> list[dict]:
    """Two message marks: the last block of the newest user message that holds no tool_result (the admin's own words, the
    boundary the next turn reads up to) and the last block of the last message (each call reads the turn so far). One block
    gets one mark. Never in place; string content becomes a block."""
    ends = {len(messages) - 1}
    for i in range(len(messages) - 1, -1, -1):
        c = messages[i].get("content")
        if messages[i].get("role") == "user" and not (isinstance(c, list) and any(isinstance(b, dict) and b.get("type") == "tool_result" for b in c)):
            ends.add(i)
            break
    out = list(messages)
    for i in ends:
        c = [{"type": "text", "text": out[i]["content"]}] if isinstance(out[i].get("content"), str) else out[i].get("content")
        if c:
            out[i] = {**out[i], "content": [*c[:-1], {**c[-1], "cache_control": _CC}]}
    return out


class _RequestDefaults:
    """The client's `messages` resource with the role's thinking, effort and static caching added to every request the
    caller did not set them on. A proxy, not an httpx hook: the SDK still builds, streams and parses the request
    itself, so its streaming and error classes are untouched (a hook would have to rewrite the body and its length).
    Paths that would skip the defaults are wrapped (raw and streaming response) or refused (batches)."""
    _WRAPPED = ("with_raw_response", "with_streaming_response")

    def __init__(self, inner: Any, defaults: dict, static: bool = False, mode: str = "static"):
        self._inner, self._defaults, self._static, self._mode = inner, defaults, static, mode

    def _kw(self, kw: dict) -> dict:
        out = {**self._defaults, **kw}
        if "output_config" in self._defaults and "output_config" in kw:
            out["output_config"] = {**self._defaults["output_config"], **(kw["output_config"] or {})}
        if self._static:  # system up to CALLER_SECTION and the last tool; messages only with history or turns
            if m := out.get("messages"):
                out["messages"] = [{**x, "content": [_strip_cc(b) for b in x["content"]]} if isinstance(x.get("content"), list) else x for x in m]
                if self._mode == "history":
                    out["messages"] = _history_marked(out["messages"])
                elif self._mode == "turns":
                    out["messages"] = _turns_marked(out["messages"])
            if s := out.get("system"):
                out["system"] = _cached_system([{"type": "text", "text": s}] if isinstance(s, str) else list(s))
            if t := out.get("tools"):
                out["tools"] = [*({k: v for k, v in x.items() if k != "cache_control"} for x in t[:-1]), {**t[-1], "cache_control": _CC}]  # only this proxy marks
        return out

    def create(self, **kw):
        return self._inner.create(**self._kw(kw))

    def stream(self, **kw):
        return self._inner.stream(**self._kw(kw))

    def count_tokens(self, **kw):
        return self._inner.count_tokens(**self._kw(kw))

    def parse(self, **kw):
        return self._inner.parse(**self._kw(kw))

    def __getattr__(self, name):
        if name == "batches":
            _refuse()
        got = getattr(self._inner, name)
        return _RequestDefaults(got, self._defaults, self._static, self._mode) if name in self._WRAPPED else got


def _with_role_settings(client: Any, r: Resolved, caching: Any = None) -> Any:
    """The client unchanged unless the role sets thinking or effort, or the entry declares ephemeral caching. Every
    role on such an entry is cached: the proxy marks the fixed system prefix and the last tool, and the livekit plugin
    is never given caching of its own. `caching` is the one in force (a caller's choice over the role's): "history"
    adds the conversation (_history_marked): the caller's words and the caller section then enter the provider's cache.
    "turns" (the builder) marks the admin's newest message and the request's end (_turns_marked)."""
    caching = r.caching if caching is None else caching
    d: dict[str, Any] = {}
    if r.thinking == "disabled":
        d["thinking"] = {"type": "disabled"}
    if r.effort:
        d["output_config"] = {"effort": r.effort}
    # cache_control only for an entry that declares ephemeral caching: another one may reject the field
    static = r.capabilities.caching == "ephemeral"
    if d or static:
        # messages is a cached_property: an instance value wins
        client.messages = _RequestDefaults(client.messages, d, static, caching if static else "static")
        # livekit-plugins-anthropic sends through client.beta.messages when a tool sets a beta flag (llm.py:289-290);
        # the beta create/stream/count_tokens/parse take the same thinking, output_config and cache_control
        if beta := getattr(client, "beta", None):
            beta.messages = _RequestDefaults(beta.messages, d, static, caching if static else "static")
    return client


def _build(r: Resolved, *, is_async: bool) -> BoundSDK:
    _register_price(r)
    if r.kind.startswith("anthropic"):
        cls = anthropic.AsyncAnthropic if is_async else anthropic.Anthropic
        return BoundSDK(_with_role_settings(cls(**_anthropic_kwargs(r, is_async=is_async)), r), r)
    key = read_secret_file(r.secret_file, entry=r.entry_name) if r.secret_file else None
    http = None
    if r.data_leaves_machine:  # a remote model: public CAs only, as for Anthropic. A loopback one keeps the SDK's client
        http = (httpx2.AsyncClient if is_async else httpx2.Client)(verify=public_context())
    return BoundSDK((AsyncOpenAICompatSDK if is_async else OpenAICompatSDK)(r, key, http_client=http), r)


def build_for(reg: Providers, r: Resolved, *, is_async: bool = False) -> BoundSDK:
    """A client for a Resolved a caller built itself (the studio assistant swaps in its own key): the same Anthropic
    base-url and local-profile refusals as every other client."""
    reg.require_clean_anthropic_env(r)
    return _build(r, is_async=is_async)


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


def make_async_sdk(role: str, *, agent: str | None = None, registry: Providers | None = None,
                   entry: str | None = None) -> BoundSDK:
    return _build(_resolve(_registry(registry), role, agent, entry), is_async=True)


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
    except (ValueError, AttributeError):  # not JSON, not a dict: no type
        err = None
    if err is not None:
        facts["type"] = err if isinstance(err, str) and err in _ERROR_TYPES else "other"
    if _REQ_ID.fullmatch(rid := response.headers.get("request-id", "")):
        facts["req_id"] = rid
    try:
        model = json.loads(response.request.content).get("model")
    except (ValueError, AttributeError, RuntimeError):  # no request, a streamed body not read, not JSON, not a dict: no model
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
        response._content = b"{}"  # httpx keeps the body here (a test checks the name)


def _blank_error_body_sync(response) -> None:
    if response.status_code >= 300:
        response.read()
        response.extensions["synapse_facts"] = _error_facts(response)
        response._content = b"{}"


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
    if isinstance(phase := root.__cause__, httpx2.TransportError):  # ConnectTimeout vs ReadTimeout: the class name only
        text += f" ({type(phase).__name__})"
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
            limits=httpx2.Limits(max_connections=50, max_keepalive_connections=50, keepalive_expiry=CLIENT_KEEPALIVE_S),
            event_hooks={"response": [_blank_error_body]}))


def _livekit_one(r: Resolved, caching: bool | str):
    """One LiveKit LLM for one entry. The SDK's own retries are off unless the role sets them: the framework retries."""
    llm = _livekit_model(r, caching)
    # Two entries can share a model, so the model name cannot name the entry. The event carries the LLM's label: make it unique per entry.
    llm._label = f"{llm.label}:{r.entry_name}"
    llm.synapse_entries = {llm.label: r.entry_name}  # label -> entry: the usage row names the entry that answered
    return llm


def _livekit_model(r: Resolved, caching: bool | str):
    _register_price(r)
    from livekit.plugins import anthropic as lk_anthropic
    from livekit.plugins import openai as lk_openai
    if r.kind.startswith("anthropic"):
        # the plugin ends a request on a user turn only for claude-sonnet-4-6 / claude-opus-4-6; newer models reject a trailing assistant
        # turn (prefill) with a 400, and older ones only allow it, which nothing here uses. So: every Claude model.
        from livekit.plugins.anthropic import llm as lk_anthropic_llm
        lk_anthropic_llm._model_disables_prefill = lambda model: True  # a test sends a real request through the plugin, so a rename shows
        kw = {"max_retries": 0, **_anthropic_kwargs(r)}
        key = kw.get("api_key", "unused-profile-auth")  # the plugin insists on a key string; the login profile is what is used
        return _safe_errors(lk_anthropic.LLM(model=r.model, max_tokens=1024, client=_with_role_settings(anthropic.AsyncAnthropic(http_client=kw.pop("http_client"), **kw), r, caching), api_key=key))
    key = read_secret_file(r.secret_file, entry=r.entry_name) if r.secret_file else None
    compat = r.kind == "openai-compatible"
    return _safe_errors(lk_openai.LLM(
        model=r.model,
        client=_openai_client(r, key), _strict_tool_schema=not compat, **({"prompt_cache_breakpoints": False} if compat else {}),
        **({"extra_body": {"reasoning_effort": r.reasoning_effort}} if r.reasoning_effort else {})))


def make_livekit_llm(role: str, *, agent: str | None = None, registry: Providers | None = None, caching: bool | str | None = None,
                     pinned: Callable[[], bool] = lambda: False, entry: str | None = None):
    """The LLM an AgentSession uses for this role. With a fallback list it is a GuardedFallback. `entry` names an entry
    other than the role's own (a replay grades a candidate model alone, so it gets no fallback)."""
    reg = _registry(registry)
    r = _resolve(reg, role, agent, entry)
    caching = r.caching if caching is None else caching  # the role's setting unless the caller says
    primary = _livekit_one(r, caching)
    if entry is not None or not r.fallback:
        return primary
    from synapse.providers.fallback import GuardedFallback
    others = [_resolve(reg, role, agent, n) for n in r.fallback]
    llms = [primary, *(_livekit_one(o, caching) for o in others)]
    guarded = GuardedFallback(llms, names=[r.entry_name, *r.fallback], role=r.role, attempt_timeout=r.timeout_s or 5.0, pinned=pinned)
    guarded.synapse_entries = {k: e for x in llms for k, e in x.synapse_entries.items()}
    return guarded
