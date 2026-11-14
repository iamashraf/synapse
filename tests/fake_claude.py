"""A scripted stand-in for anthropic.Anthropic: replies are returned (or raised) in order; calls are recorded."""
import asyncio
import copy
from dataclasses import dataclass
from types import SimpleNamespace

import anthropic
import httpx2  # the anthropic SDK's own HTTP client; its errors take httpx2 requests and responses

_REQUEST = httpx2.Request("POST", "https://api.anthropic.invalid/v1/messages")
_STATUS = {400: anthropic.BadRequestError, 401: anthropic.AuthenticationError, 403: anthropic.PermissionDeniedError,
           404: anthropic.NotFoundError, 429: anthropic.RateLimitError, 500: anthropic.InternalServerError,
           503: anthropic.ServiceUnavailableError, 504: anthropic.DeadlineExceededError, 529: anthropic.OverloadedError}


class FakeSDK:
    def __init__(self, replies: list):
        self.replies = list(replies)
        self.calls: list[dict] = []
        self.messages = self

    def _next(self, kw):
        self.calls.append(copy.deepcopy(kw))  # the harness keeps appending to its message list
        reply = self.replies.pop(0)
        if isinstance(reply, BaseException):
            raise reply
        return reply

    def create(self, **kw):
        return self._next(kw)

    def count_tokens(self, **kw):
        return self._next(kw)


def _usage(inp, out):
    return SimpleNamespace(input_tokens=inp, output_tokens=out)


def text_reply(text, inp=100, out=20):
    return SimpleNamespace(content=[SimpleNamespace(type="text", text=text)], usage=_usage(inp, out), stop_reason="end_turn")


_ids = iter(range(1, 1_000_000))


def tool_reply(name, input, inp=100, out=20):
    block = SimpleNamespace(type="tool_use", id=f"toolu_{next(_ids)}", name=name, input=input)
    return SimpleNamespace(content=[block], usage=_usage(inp, out), stop_reason="tool_use")


def count_reply(n):
    return SimpleNamespace(input_tokens=n)


def api_error():
    return anthropic.APIConnectionError(request=_REQUEST)


def status_error(code):
    return _STATUS[code](f"status {code}", response=httpx2.Response(code, request=_REQUEST), body=None)


@dataclass
class Delay:
    """A reply that arrives after `seconds`."""
    seconds: float
    reply: object


class AsyncFakeSDK(FakeSDK):
    """A scripted stand-in for anthropic.AsyncAnthropic: messages.create is a coroutine."""

    async def create(self, **kw):
        reply = self._next(kw)
        if isinstance(reply, Delay):
            await asyncio.sleep(reply.seconds)
            reply = reply.reply
        if isinstance(reply, BaseException):
            raise reply
        return reply
