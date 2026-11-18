"""A scripted chat model for session tests: no network, no Claude.

Adapted from livekit/agents `tests/fake_llm.py` (Apache-2.0, commit b36a4af), copied 2026-11-13 and changed for the
installed livekit-agents 1.8.11 `LLM` API. Changes: it keeps a copy of every request's chat context, keys a response
on the last user or system message text (or the last function output), returns several responses for one key in
the order given, and has the `call` and `say` helpers. No timing fields: a reply is immediate (`request_times` says when each call was made).

It sits beside tests/fake_claude.py, which fakes the Anthropic SDK for the eval harness; the two serve different layers.
"""
from __future__ import annotations

import json
import time
from collections import defaultdict, deque
from dataclasses import dataclass, field
from itertools import count
from typing import Any

from livekit.agents.llm import LLM, ChatChunk, ChatContext, ChoiceDelta, CompletionUsage, FunctionToolCall, LLMStream, Tool, ToolChoice
from livekit.agents.types import DEFAULT_API_CONNECT_OPTIONS, NOT_GIVEN, APIConnectOptions, NotGivenOr

_ids = count(1)


@dataclass
class Response:
    key: str
    content: str = ""
    tool_calls: list[FunctionToolCall] = field(default_factory=list)


def say(key: str, text: str) -> Response:
    """When the last item's text is `key`, the model speaks `text`."""
    return Response(key, content=text)


def call(key: str, tool: str, **args: Any) -> Response:
    """When the last item's text is `key`, the model calls `tool` with `args` and says nothing."""
    return Response(key, tool_calls=[FunctionToolCall(name=tool, arguments=json.dumps(args), call_id=f"call_{next(_ids)}")])


def calls(key: str, *tool_calls: tuple[str, dict[str, Any]]) -> Response:
    """When the last item's text is `key`, the model calls several tools in ONE turn, given as (tool, args) pairs."""
    return Response(key, tool_calls=[FunctionToolCall(name=t, arguments=json.dumps(a), call_id=f"call_{next(_ids)}")
                                     for t, a in tool_calls])


class FakeLLM(LLM):
    def __init__(self, responses: list[Response] | None = None, usage: tuple[int, int] | None = None) -> None:
        super().__init__()
        self.usage = usage  # (input, output) tokens: every request then reports them through the library's metrics event
        self._queues: dict[str, deque[Response]] = defaultdict(deque)
        for r in responses or []:
            self._queues[r.key].append(r)
        self.requests: list[ChatContext] = []  # a copy of the chat context of every model call, in order
        self.request_times: list[float] = []  # time.monotonic() of each of those calls
        self.extra_kwargs: list = []  # the extra_kwargs of every model call (NOT_GIVEN when none)
        self.tools: list[list[str]] = []  # the names of the tools each of those calls was given, sorted

    def next_response(self, key: str) -> Response | None:
        q = self._queues.get(key)
        return q.popleft() if q else None  # an unscripted key, or one used up, is an empty reply

    def chat(
        self,
        *,
        chat_ctx: ChatContext,
        tools: list[Tool] | None = None,
        conn_options: APIConnectOptions = DEFAULT_API_CONNECT_OPTIONS,
        parallel_tool_calls: NotGivenOr[bool] = NOT_GIVEN,
        tool_choice: NotGivenOr[ToolChoice] = NOT_GIVEN,
        extra_kwargs: NotGivenOr[dict[str, Any]] = NOT_GIVEN,
    ) -> LLMStream:
        self.requests.append(chat_ctx.copy())
        self.extra_kwargs.append(extra_kwargs)
        self.request_times.append(time.monotonic())
        self.tools.append(sorted(t.id for t in tools or []))
        return FakeLLMStream(self, chat_ctx=chat_ctx, tools=tools or [], conn_options=conn_options)


class FakeLLMStream(LLMStream):
    def __init__(self, llm: FakeLLM, *, chat_ctx: ChatContext, tools: list[Tool], conn_options: APIConnectOptions) -> None:
        super().__init__(llm, chat_ctx=chat_ctx, tools=tools, conn_options=conn_options)
        self._fake = llm

    async def _run(self) -> None:
        resp = self._fake.next_response(self._key())
        if resp is not None and resp.content:
            self._send(delta=resp.content)
        if resp is not None and resp.tool_calls:
            self._send(tool_calls=resp.tool_calls)
        if self._fake.usage and resp is not None:
            i, o = self._fake.usage
            self._event_ch.send_nowait(ChatChunk(id=str(id(self)), usage=CompletionUsage(prompt_tokens=i, completion_tokens=o, total_tokens=i + o)))

    def _send(self, *, delta: str | None = None, tool_calls: list[FunctionToolCall] | None = None) -> None:
        self._event_ch.send_nowait(ChatChunk(id=str(id(self)), delta=ChoiceDelta(
            role="assistant", content=delta, tool_calls=tool_calls or [])))

    def _key(self) -> str:
        assert self.chat_ctx.items
        item = self.chat_ctx.items[-1]
        # a caller's turn, or generate_reply(instructions=...)
        if item.type == "message" and item.role in ("user", "system") and (text := item.text_content):
            return text
        if item.type == "function_call_output":
            return item.output
        raise ValueError(f"No input text found: {item}")
