import json

import httpx2

from fake_openai_server import FakeOpenAI, Text, ToolCall

BODY = {"model": "m", "stream": True, "stream_options": {"include_usage": True},
        "messages": [{"role": "user", "content": "say hi please"}]}


def test_fake_server_streams_and_reports_usage():
    with FakeOpenAI([Text("hello big world", 9, 3)]) as srv:
        assert srv.base_url.startswith("http://127.0.0.1:")
        r = httpx2.post(f"{srv.base_url}/chat/completions", json=BODY, headers={"Authorization": "Bearer k"}, timeout=5)
        assert srv.requests[0]["messages"] == BODY["messages"] and srv.requests[0].authorization == "Bearer k"
    lines = [x[6:] for x in r.text.splitlines() if x.startswith("data: ")]
    assert lines[-1] == "[DONE]"
    chunks = [json.loads(x) for x in lines[:-1]]
    assert "".join(c["choices"][0]["delta"].get("content", "") for c in chunks if c["choices"]) == "hello big world"
    assert chunks[-1]["choices"] == [] and chunks[-1]["usage"] == {"prompt_tokens": 9, "completion_tokens": 3, "total_tokens": 12}


def test_fake_server_non_streaming_and_default_counts():
    with FakeOpenAI() as srv:
        r = httpx2.post(f"{srv.base_url}/chat/completions", json={**BODY, "stream": False}, timeout=5)
        assert httpx2.get(f"{srv.base_url}/models", timeout=5).json()["data"][0]["id"] == "fake-model"
        srv.reset()
        assert srv.requests == []
    assert r.json()["choices"][0]["message"]["content"] == "ok" and r.json()["usage"]["prompt_tokens"] == 3


def test_fake_server_calls_the_forced_tool_unless_told_not_to():
    tool = {"type": "function", "function": {"name": "f", "parameters": {"type": "object", "required": ["a"]}}}
    body = {"model": "m", "messages": [{"role": "user", "content": "x"}], "tools": [tool],
            "tool_choice": {"type": "function", "function": {"name": "f"}}}
    with FakeOpenAI() as srv:
        call = httpx2.post(f"{srv.base_url}/chat/completions", json=body, timeout=5).json()["choices"][0]["message"]["tool_calls"][0]
    assert call["function"] == {"name": "f", "arguments": '{"a": "x"}'}
    with FakeOpenAI([ToolCall("g", "{}")]) as srv:
        call = httpx2.post(f"{srv.base_url}/chat/completions", json=body, timeout=5).json()["choices"][0]["message"]["tool_calls"][0]
    assert call["function"]["name"] == "g"  # a scripted step wins over the default
