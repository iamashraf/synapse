"""Task 11a: GraphLLM, the LangGraph engine's model path. It reads the engine's cached position only, never the
graph; a cancelled or speculative chat() leaves the position and the graph untouched. No network, no model."""
import asyncio

import pytest

pytest.importorskip("langgraph")
from test_flow_engine_langgraph import at, lg
from test_worker_flow import Scripted, ScriptedStream, chunk, collect, tool_set
from test_worker_flow_engine import clock, d, pv  # noqa: F401 (clock is a fixture)

from livekit.agents import llm
from livekit.agents.llm import ChoiceDelta, CompletionUsage, FunctionToolCall
from synapse.workers.base import STEP_REFUSED_TOOL
from synapse.workers.flow_langgraph import GraphLLM


class NoGraph:
    """A graph stub: any use of it fails the test."""
    def __getattr__(self, name):
        raise AssertionError(f"the graph was touched: {name}")


def graph_llm(inner, step="lost_card"):
    e, *_ = lg()
    e.view, e._lg = pv(step), NoGraph()  # a position, and no graph to read
    g = e.llm(inner)
    assert isinstance(g, GraphLLM)
    return g


def test_graph_llm_forwards_text_chunks_in_order():
    chunks = [chunk(delta=ChoiceDelta(role="assistant", content=t)) for t in ("one ", "two ", "three")]
    assert asyncio.run(collect(graph_llm(Scripted(chunks)), tool_set())) == chunks


def test_graph_llm_forwards_tool_call_and_usage_chunks_unchanged():
    tc = FunctionToolCall(name="list_cards", arguments="{}", call_id="call_1")
    usage = CompletionUsage(completion_tokens=3, prompt_tokens=5, total_tokens=8)
    chunks = [chunk(delta=ChoiceDelta(role="assistant", content="hi")), chunk(delta=ChoiceDelta(tool_calls=[tc])), chunk(usage=usage)]
    inner = Scripted(chunks)
    assert asyncio.run(collect(graph_llm(inner), tool_set())) == chunks
    assert inner.offered == [["list_cards", "transfer"]]  # the step's tools, plus transfer for its handoff edge


def test_graph_llm_tool_outside_step_gets_refusal_result_never_silence():
    tc = FunctionToolCall(name="check_verification", arguments='{"x": 1}', call_id="call_1")  # not a lost_card tool
    out = asyncio.run(collect(graph_llm(Scripted([chunk(delta=ChoiceDelta(tool_calls=[tc]))])), tool_set()))
    assert [c.delta.tool_calls[0].name for c in out] == [STEP_REFUSED_TOOL] and len(out) == 1
    assert (out[0].delta.tool_calls[0].call_id, out[0].delta.tool_calls[0].arguments) == ("call_1", "{}")


def test_graph_llm_refuses_non_agent_step_before_any_token():
    inner = Scripted([chunk(delta=ChoiceDelta(role="assistant", content="never"))])
    for step in ("bye",):  # an end step; action and confirm get a tool-less model (test_flow_graph_review_fixes)
        with pytest.raises(Exception):
            asyncio.run(collect(graph_llm(inner, step), tool_set()))
    assert inner.offered == []  # the model was never asked


def test_graph_llm_label_and_model_come_from_inner():
    inner = Scripted([])
    g = graph_llm(inner)
    assert (g.label, g.model, g.provider) == (inner.label, "scripted-model", "scripted-provider")


def test_graph_llm_never_touches_the_graph():
    inner = Scripted([chunk(delta=ChoiceDelta(role="assistant", content="x"))])
    assert len(asyncio.run(collect(graph_llm(inner), tool_set()))) == 1  # NoGraph raises on any access


class Slow(Scripted):
    """Says one chunk, then waits (until released), and records the context of every request."""
    def __init__(self):
        super().__init__([chunk(delta=ChoiceDelta(role="assistant", content="part "))])
        self.release, self.contexts = asyncio.Event(), []

    def chat(self, *, chat_ctx, tools=None, conn_options=None, **kw):
        self.contexts.append([i.text_content for i in chat_ctx.items])
        return SlowStream(self, chat_ctx=chat_ctx, tools=tools or [], conn_options=conn_options)


class SlowStream(ScriptedStream):
    async def _run(self):
        await super()._run()
        await self._llm.release.wait()


def ctx(*texts):
    c = llm.ChatContext.empty()
    for t in texts:
        c.add_message(role="user", content=t)
    return c


async def snapshot(e):
    s = await e._lg.aget_state(e._cfg)
    return e.view, e._gseq, s.next, dict(s.values)


async def cancel_midstream(g):
    """Start a chat, read its first chunk, then cancel the task that reads it."""
    got = asyncio.Event()

    async def read():
        async with g.chat(chat_ctx=ctx("hello"), tools=tool_set()) as stream:
            async for _ in stream:
                got.set()
    t = asyncio.ensure_future(read())
    await got.wait()
    t.cancel()
    await asyncio.gather(t, return_exceptions=True)


def started(clock):  # noqa: F811
    e, c, r, _ = lg(flow=d("lost_card", seq=2, effects_done=True))
    return e


def test_cancelled_stream_leaves_position_unchanged(clock):
    async def go():
        e = started(clock)
        await e.start()
        before = await snapshot(e)
        await cancel_midstream(e.llm(Slow()))
        assert await snapshot(e) == before and e.holds == 0
        await e.aclose()
    asyncio.run(go())


def test_cancelled_stream_leaves_graph_ready_for_next_turn(clock):
    async def go():
        e = started(clock)
        await e.start()
        inner = Slow()
        g = e.llm(inner)
        await cancel_midstream(g)
        inner.release.set()
        out = await collect(g, tool_set())  # a second chat() succeeds
        assert [c.delta.content for c in out] == ["part "]
        assert inner.contexts == [["hello"], []]  # the model's input is the context LiveKit passes, nothing the engine kept
        await e.observed(d("freeze_confirm", seq=3, deadline_in=100.0,
                           path=[{"step": "freeze_confirm", "event": "confirm_request_freeze", "at": 1}]))
        assert await at(e) == ("freeze_confirm__wait",)  # the graph still moves
        await e.aclose()
    asyncio.run(go())


def test_speculative_chat_cancelled_often_is_harmless(clock):
    async def go():
        e = started(clock)
        await e.start()
        inner = Slow()
        g = e.llm(inner)
        before = await snapshot(e)
        for i in range(20):
            s = g.chat(chat_ctx=ctx(f"spec {i}"), tools=tool_set())
            if i % 2:
                await asyncio.sleep(0)  # some get as far as starting
            await s.aclose()
        inner.release.set()
        assert await snapshot(e) == before
        out = await collect(g, tool_set())
        assert [c.delta.content for c in out] == ["part "] and await snapshot(e) == before
        await e.aclose()
    asyncio.run(go())


def test_graph_state_holds_no_conversation_text(clock):
    async def go():
        e = started(clock)
        await e.start()
        inner = Slow()
        inner.release.set()
        await collect(e.llm(inner), tool_set())
        await e.observed(d("freeze_confirm", seq=3, deadline_in=100.0,
                           path=[{"step": "freeze_confirm", "event": "confirm_request_freeze", "at": 1}]))
        values = (await e._lg.aget_state(e._cfg)).values
        assert set(values) == {"step", "event", "seq"} and not any(
            isinstance(v, str) and " " in v for v in values.values())
        await e.aclose()
    asyncio.run(go())
