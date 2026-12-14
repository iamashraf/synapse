"""The OpenAI-compatible adapter. Callers speak Anthropic's request and reply shape; this
module translates both ways. The translation functions are pure and need no network."""
import json
import time
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any

import httpx2
import openai

from synapse.providers.errors import ModelRejected, ModelUnavailable
from synapse.providers.registry import Resolved
from synapse.providers.secrets import Redacted

DEFAULT_TIMEOUT_S = 30.0
OPENAI_URL = "https://api.openai.com/v1"
COUNT_MAX_TOKENS = 16
DROPPED = frozenset({"thinking", "cache_control", "metadata"})  # Anthropic-only options other kinds ignore
PASSED_THROUGH = {"temperature": "temperature", "top_p": "top_p", "stop_sequences": "stop"}
FINISH = {"length": "max_tokens", "tool_calls": "tool_use", "content_filter": "refusal"}


@dataclass
class Block:
    type: str  # "text" | "tool_use"
    text: str | None = None
    id: str | None = None
    name: str | None = None
    input: Any = None  # None when the tool arguments were not valid JSON


@dataclass
class SdkUsage:
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_input_tokens: int = 0
    cache_creation_input_tokens: int = 0
    estimated: bool = False  # the server sent no usage


@dataclass
class Message:
    content: list[Block] = field(default_factory=list)
    usage: SdkUsage = field(default_factory=SdkUsage)
    stop_reason: str = "end_turn"


def _text_of(content: Any) -> str:
    if isinstance(content, str):
        return content
    return "".join(b.get("text", "") for b in content if b.get("type") == "text")


def _convert_message(m: dict) -> list[dict]:
    role, content = m["role"], m["content"]
    if isinstance(content, str):
        return [{"role": role, "content": content}]
    out, text = [], _text_of(content)
    for b in content:
        if b["type"] not in ("text", "tool_use", "tool_result"):
            raise ValueError(f"unsupported content block {b['type']}")
    if role == "user":
        # tool results first: the server wants them straight after the assistant's tool calls
        out += [{"role": "tool", "tool_call_id": b["tool_use_id"], "content": _text_of(b["content"])}
                for b in content if b["type"] == "tool_result"]
        return out + ([{"role": "user", "content": text}] if text else [])
    calls = [{"id": b["id"], "type": "function", "function": {"name": b["name"], "arguments": json.dumps(b["input"])}}
             for b in content if b["type"] == "tool_use"]
    msg = {"role": "assistant", "content": text or None}
    return [{**msg, "tool_calls": calls} if calls else {**msg, "content": text}]


def _convert_tool_choice(tc: dict) -> str | dict:
    kind = tc["type"]
    if kind == "tool":
        return {"type": "function", "function": {"name": tc["name"]}}
    if kind in ("auto", "none"):
        return kind
    if kind == "any":
        return "required"
    raise ValueError(f"unsupported tool_choice {kind}")


def forced_tool(kw: dict, entry: Resolved) -> tuple[str, ...]:
    """The tool names a forced request may answer with when the entry sends it as a JSON-schema reply (forced_tool_via
    response_format): the named tool, or every tool for tool_choice "any". Empty otherwise."""
    tc, tools = kw.get("tool_choice"), kw.get("tools") or []
    if entry.forced_tool_via != "response_format" or not tc or not tools or tc["type"] not in ("tool", "any"):
        return ()
    return tuple(t["name"] for t in tools) if tc["type"] == "any" else (tc["name"],)


def _forced_schema(forced: tuple[str, ...], tools: list[dict]) -> dict:
    """One tool: its own input schema. Several ("any"): a tagged union {"tool": name, "input": that tool's arguments},
    so the server constrains both the choice and the arguments that go with it."""
    by_name = {t["name"]: t["input_schema"] for t in tools}
    missing = [n for n in forced if n not in by_name]
    if missing:
        raise ValueError(f"tool_choice names {missing[0]}, which is not in tools")
    if len(forced) == 1:
        return by_name[forced[0]]
    return {"type": "object", "anyOf": [
        {"type": "object", "properties": {"tool": {"const": n}, "input": by_name[n]}, "required": ["tool", "input"],
         "additionalProperties": False} for n in forced]}


def to_openai_request(kw: dict, entry: Resolved) -> dict:
    """Anthropic-shaped keyword arguments to an OpenAI chat request. An option nobody mapped is refused by name,
    never silently dropped."""
    forced = forced_tool(kw, entry)
    kw = dict(kw)
    system = kw.pop("system", None)
    messages = [{"role": "system", "content": _text_of(system)}] if system else []
    for m in kw.pop("messages"):
        messages += _convert_message(m)
    req: dict[str, Any] = {"model": kw.pop("model", None) or entry.model, "messages": messages}
    if "max_tokens" in kw:
        req[entry.max_tokens_param] = kw.pop("max_tokens")
    tools = kw.pop("tools", None)
    tc = kw.pop("tool_choice", None)
    if forced:
        # no tools on the wire: the server constrains the reply to the schema, from_openai_reply makes it a tool_use
        name = forced[0] if len(forced) == 1 else "tool_call"
        req["response_format"] = {"type": "json_schema", "json_schema": {"name": name, "schema": _forced_schema(forced, tools)}}
    elif tools:
        req["tools"] = [{"type": "function", "function": {
            "name": t["name"], **({"description": t["description"]} if "description" in t else {}),
            "parameters": t["input_schema"]}} for t in tools]
    if tc and tools and not forced:
        req["tool_choice"] = _convert_tool_choice(tc)
    if entry.reasoning_effort:
        req["extra_body"] = {"reasoning_effort": entry.reasoning_effort}  # the entry's data, e.g. "none" for qwen3
    for name in DROPPED & kw.keys():
        del kw[name]
    for name, target in PASSED_THROUGH.items():
        if name in kw:
            req[target] = kw.pop(name)
    if kw:
        raise ValueError(f"unsupported option {', '.join(sorted(kw))}")
    return req


def _tool_block(tc) -> Block | None:
    fn = getattr(tc, "function", None)
    if fn is None:
        return None
    try:
        args = json.loads(fn.arguments or "{}")
    except ValueError:
        args = None  # the judge's schema check turns this into a JudgeError
    return Block("tool_use", id=tc.id, name=fn.name, input=args)


def _forced_block(text: str | None, forced: tuple[str, ...]) -> Block:
    """A JSON-schema reply as the tool_use the caller asked for. Input None when it is not a JSON object, or (several
    tools) not {"tool": one of them, "input": an object}: the caller's check refuses it, so a bad reply is never taken
    as an answer."""
    try:
        args = json.loads(text or "")
    except ValueError:
        args = None
    name = forced[0]
    if len(forced) > 1:
        tool = args.get("tool") if isinstance(args, dict) else None
        name, args = (tool, args.get("input")) if tool in forced else (None, None)
    return Block("tool_use", id=f"forced_{name}", name=name, input=args if isinstance(args, dict) else None)


def from_openai_reply(resp, forced: tuple[str, ...] = ()) -> Message:
    choice = resp.choices[0] if resp.choices else None
    blocks: list[Block] = []
    if choice is not None:
        calls = [b for tc in (choice.message.tool_calls or []) if (b := _tool_block(tc))]
        if forced and not calls:
            blocks.append(_forced_block(choice.message.content, forced))
        elif choice.message.content:
            blocks.append(Block("text", text=choice.message.content))
        blocks += calls
    u = resp.usage
    if u is None:
        usage = SdkUsage(estimated=True)
    else:
        cached = getattr(getattr(u, "prompt_tokens_details", None), "cached_tokens", 0) or 0
        usage = SdkUsage(max(0, (u.prompt_tokens or 0) - cached), u.completion_tokens or 0, cache_read_input_tokens=cached)
    stop = FINISH.get(choice.finish_reason if choice else None, "end_turn")
    return Message(blocks, usage, "tool_use" if forced and stop == "end_turn" else stop)


def map_error(e: Exception) -> Exception | None:
    """The one place an SDK error becomes ours. Never the body: it may echo the request."""
    if isinstance(e, (openai.APIConnectionError, openai.RateLimitError, openai.InternalServerError)):
        return ModelUnavailable(type(e).__name__)
    if isinstance(e, openai.APIStatusError):
        return ModelUnavailable(type(e).__name__) if e.status_code >= 500 else ModelRejected(e.status_code)
    if isinstance(e, openai.APIError):
        return ModelUnavailable(type(e).__name__)
    return None


def _client_args(entry: Resolved, key: Redacted | None, http_client, default_client) -> dict:
    return {"api_key": key.reveal() if key else "local",  # always explicit, so OPENAI_API_KEY is never read
            "base_url": entry.base_url or OPENAI_URL,  # never None: the SDK would read OPENAI_BASE_URL
            "timeout": httpx2.Timeout(entry.timeout_s or DEFAULT_TIMEOUT_S, connect=entry.connect_timeout_s),
            "max_retries": entry.retries or 0,
            # redirects off: a gateway's 307 would re-send the key and the speech to another origin
            "http_client": http_client if http_client is not None else default_client(follow_redirects=False)}


def _count_request(kw: dict) -> dict:
    return {**kw, "max_tokens": COUNT_MAX_TOKENS}


def _count_reply(m: Message) -> SimpleNamespace:
    if m.usage.estimated:
        raise ModelRejected("no usage")
    return SimpleNamespace(input_tokens=m.usage.input_tokens)


class OpenAICompatSDK:
    """Looks like anthropic.Anthropic for the two calls the harness makes."""

    def __init__(self, entry: Resolved, key: Redacted | None = None, *, http_client=None):
        self.entry = entry
        self._client = openai.OpenAI(**_client_args(entry, key, http_client, openai.DefaultHttpxClient))
        self.messages = self

    def create(self, **kw) -> Message:
        req = to_openai_request(kw, self.entry)
        err = None
        try:
            return from_openai_reply(self._client.chat.completions.create(**req, stream=False), forced_tool(kw, self.entry))
        except openai.OpenAIError as e:
            err = map_error(e) or e
        raise err  # outside the except block: the openai error (body, URL) is not left as __context__

    def count_tokens(self, **kw) -> SimpleNamespace:
        return _count_reply(self.create(**_count_request(kw)))

    def list_models(self) -> list[str]:
        err = None
        try:
            return [m.id for m in self._client.models.list()]
        except openai.OpenAIError as e:
            err = map_error(e) or e
        raise err  # outside the except block: the openai error (body, URL) is not left as __context__

    def stream(self, **kw) -> dict:
        """One streaming call, for the probe: chunks seen, the text, whether the last chunk had usage, and timings."""
        req = to_openai_request(kw, self.entry)
        start, first, chunks, text, usage = time.monotonic(), None, 0, [], None
        err = None
        try:
            for c in self._client.chat.completions.create(**req, stream=True, stream_options={"include_usage": True}):
                if c.usage is not None:
                    usage = c.usage.completion_tokens
                if c.choices and c.choices[0].delta.content:
                    first = first or time.monotonic() - start
                    chunks, text = chunks + 1, [*text, c.choices[0].delta.content]
        except openai.OpenAIError as e:
            err = map_error(e) or e
        if err is not None:
            raise err  # outside the except block: the openai error (body, URL) is not left as __context__
        total = time.monotonic() - start
        return {"chunks": chunks, "text": "".join(text), "first_token_s": first, "completion_tokens": usage,
                "tokens_per_s": (usage / total) if usage and total > 0 else None}

    def close(self) -> None:
        self._client.close()


class AsyncOpenAICompatSDK:
    def __init__(self, entry: Resolved, key: Redacted | None = None, *, http_client=None):
        self.entry = entry
        self._client = openai.AsyncOpenAI(**_client_args(entry, key, http_client, openai.DefaultAsyncHttpxClient))
        self.messages = self

    async def create(self, **kw) -> Message:
        req = to_openai_request(kw, self.entry)
        err = None
        try:
            return from_openai_reply(await self._client.chat.completions.create(**req, stream=False), forced_tool(kw, self.entry))
        except openai.OpenAIError as e:
            err = map_error(e) or e
        raise err  # outside the except block: the openai error (body, URL) is not left as __context__

    async def count_tokens(self, **kw) -> SimpleNamespace:
        return _count_reply(await self.create(**_count_request(kw)))

    async def list_models(self) -> list[str]:
        err = None
        try:
            return [m.id async for m in self._client.models.list()]
        except openai.OpenAIError as e:
            err = map_error(e) or e
        raise err  # outside the except block: the openai error (body, URL) is not left as __context__

    async def close(self) -> None:
        await self._client.close()

