"""A scripted OpenAI-compatible server on an ephemeral loopback port: the only model endpoint the provider tests use.

    with FakeOpenAI([Text("hello")]) as srv:
        srv.base_url   # http://127.0.0.1:<port>/v1
        srv.requests   # one dict per chat request: the parsed body, with .authorization holding the header value

A script is a list of steps consumed in order. When it runs out, the server acts like a plain model: a forced tool
choice is answered with that tool, an offered tool is called, and anything else gets a short text. Token counts are
len(text.split()) unless a step sets them."""
import asyncio
import json
import threading
import time
from dataclasses import dataclass

import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, StreamingResponse

from synapse.serving import server_config


@dataclass
class Text:
    text: str = "hello"
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    finish_reason: str | None = None


@dataclass
class ToolCall:
    name: str
    args_json: str = "{}"
    prompt_tokens: int | None = None
    completion_tokens: int | None = None


@dataclass
class Status:
    code: int


@dataclass
class Hang:
    pass


@dataclass
class SlowStream:
    first_delay: float = 0.0
    gap: float = 0.0
    text: str = "a slow reply"


@dataclass
class Truncate:
    window_tokens: int


@dataclass
class BadJson:
    name: str = "record_verdict"


@dataclass
class NoUsage:
    inner: Text | ToolCall


class Req(dict):
    """The parsed request body; .authorization is the Authorization header as received."""
    authorization: str | None = None


def _words(x) -> int:
    if isinstance(x, str):
        return len(x.split())
    if isinstance(x, list):
        return sum(_words(p.get("text", "") if isinstance(p, dict) else p) for p in x)
    return 0


def _prompt_tokens(body: dict) -> int:
    return sum(_words(m.get("content")) for m in body.get("messages", []))


class FakeOpenAI:
    def __init__(self, script: list | None = None, *, honour_tool_choice: bool = True, supports_tools: bool = True,
                 models: list[str] | None = None, window_tokens: int | None = None):
        self.script = list(script or [])
        self.honour_tool_choice, self.supports_tools = honour_tool_choice, supports_tools
        self.models, self.window_tokens = models if models is not None else ["fake-model"], window_tokens
        self.requests: list[Req] = []
        self._stopping = False
        self.app = self._build()

    # --- plumbing -------------------------------------------------------------------------------------------------

    def reset(self) -> None:
        self.requests.clear()

    def __enter__(self) -> "FakeOpenAI":
        self.server = uvicorn.Server(server_config(self.app, "127.0.0.1", 0))  # ephemeral loopback port
        self.thread = threading.Thread(target=self.server.run, daemon=True)
        self.thread.start()
        deadline = time.monotonic() + 10
        while not self.server.started and time.monotonic() < deadline:
            time.sleep(0.02)
        assert self.server.started, "fake server did not start within 10 s"
        port = self.server.servers[0].sockets[0].getsockname()[1]
        self.base_url = f"http://127.0.0.1:{port}/v1"
        return self

    def __exit__(self, *exc) -> None:
        self._stopping = True  # lets a Hang step return
        self.server.should_exit = True
        self.thread.join(timeout=10)
        assert not self.thread.is_alive()

    # --- behaviour ------------------------------------------------------------------------------------------------

    def _default_step(self, body: dict):
        tools = body.get("tools") or []
        choice = body.get("tool_choice")
        if tools and isinstance(choice, dict) and self.honour_tool_choice:
            return ToolCall(choice["function"]["name"], self._args_for(tools, choice["function"]["name"]))
        if tools and choice == "required" and self.honour_tool_choice:
            return ToolCall(tools[0]["function"]["name"], self._args_for(tools, tools[0]["function"]["name"]))
        if tools and not isinstance(choice, dict) and choice != "none" and self.honour_tool_choice:
            return ToolCall(tools[0]["function"]["name"], self._args_for(tools, tools[0]["function"]["name"]))
        return Text("ok")

    @staticmethod
    def _args_for(tools: list, name: str) -> str:
        schema = next(t["function"]["parameters"] for t in tools if t["function"]["name"] == name)
        return json.dumps({k: "x" for k in schema.get("required", [])})

    def _payload(self, step, body: dict):
        """(text, tool_call or None, prompt_tokens, completion_tokens, finish_reason, with_usage)"""
        usage = True
        if isinstance(step, NoUsage):
            step, usage = step.inner, False
        prompt = _prompt_tokens(body)
        if isinstance(step, Truncate):
            return "ok", None, min(prompt, step.window_tokens), 1, "stop", usage
        if self.window_tokens is not None:
            prompt = min(prompt, self.window_tokens)
        if isinstance(step, BadJson):
            return None, (step.name, "{not json"), prompt, 1, "tool_calls", usage
        if isinstance(step, ToolCall):
            comp = step.completion_tokens or max(1, _words(step.args_json))
            return None, (step.name, step.args_json), step.prompt_tokens or prompt, comp, "tool_calls", usage
        if isinstance(step, SlowStream):
            return step.text, None, prompt, _words(step.text), "stop", usage
        return (step.text, None, step.prompt_tokens or prompt, step.completion_tokens or max(1, _words(step.text)),
                step.finish_reason or "stop", usage)

    def _completion(self, p, body: dict) -> dict:
        text, call, prompt, comp, finish, with_usage = p
        message = {"role": "assistant", "content": text}
        if call:
            message["tool_calls"] = [{"id": "call_1", "type": "function",
                                      "function": {"name": call[0], "arguments": call[1]}}]
        out = {"id": "chatcmpl-fake", "object": "chat.completion", "created": 0, "model": body.get("model", "fake"),
               "choices": [{"index": 0, "message": message, "finish_reason": finish}]}
        if with_usage:
            out["usage"] = {"prompt_tokens": prompt, "completion_tokens": comp, "total_tokens": prompt + comp}
        return out

    async def _stream(self, p, body: dict, step):
        text, call, prompt, comp, finish, with_usage = p
        first_delay, gap = (step.first_delay, step.gap) if isinstance(step, SlowStream) else (0.0, 0.0)

        def chunk(delta=None, finish_reason=None, usage=None, choices=True) -> str:
            c = {"id": "chatcmpl-fake", "object": "chat.completion.chunk", "created": 0, "model": "fake",
                 "choices": [{"index": 0, "delta": delta or {}, "finish_reason": finish_reason}] if choices else []}
            if usage:
                c["usage"] = usage
            return f"data: {json.dumps(c)}\n\n"
        await asyncio.sleep(first_delay)
        yield chunk({"role": "assistant", "content": ""})
        if call:
            yield chunk({"tool_calls": [{"index": 0, "id": "call_1", "type": "function",
                                         "function": {"name": call[0], "arguments": ""}}]})
            yield chunk({"tool_calls": [{"index": 0, "function": {"arguments": call[1]}}]})
        else:
            for i, w in enumerate(text.split(" ")):
                yield chunk({"content": w if i == 0 else " " + w})
                await asyncio.sleep(gap)
        yield chunk(finish_reason=finish)
        if with_usage and (body.get("stream_options") or {}).get("include_usage"):
            yield chunk(usage={"prompt_tokens": prompt, "completion_tokens": comp, "total_tokens": prompt + comp},
                        choices=False)
        yield "data: [DONE]\n\n"

    def _build(self) -> FastAPI:
        app = FastAPI()

        @app.get("/v1/models")
        async def models():
            return {"object": "list", "data": [{"id": m, "object": "model", "created": 0, "owned_by": "fake"}
                                               for m in self.models]}

        @app.post("/v1/chat/completions")
        async def chat(request: Request):
            body = Req(await request.json())
            body.authorization = request.headers.get("authorization")
            self.requests.append(body)
            if body.get("tools") and not self.supports_tools:
                return JSONResponse({"error": {"message": "SENTINEL-BODY does not support tools", "type": "x"}}, 400)
            step = self.script.pop(0) if self.script else self._default_step(body)
            if isinstance(step, Status):
                return JSONResponse({"error": {"message": "SENTINEL-BODY", "type": "x"}}, step.code)
            if isinstance(step, Hang):
                while not self._stopping:
                    await asyncio.sleep(0.05)
                return JSONResponse({}, 503)
            payload = self._payload(step, body)
            if body.get("stream"):
                return StreamingResponse(self._stream(payload, body, step), media_type="text/event-stream")
            return JSONResponse(self._completion(payload, body))
        return app
