"""No turn runs unbounded: the reply wall, the loop end with nobody to take the call, and the per-call tool cap."""
import asyncio
from types import SimpleNamespace

import pytest
from synapse.workers import base, lines
from synapse.workers.base import SynapseAgent
from synapse.workers.common import LlmFailures


def fc(name, args="{}", i=0):
    return SimpleNamespace(type="function_call", name=name, arguments=args, call_id=f"c{i}")


class FakeSession:
    def __init__(self, deps, max_errors=3):
        self.userdata, self.said, self.shut = deps, [], False
        self.conn_options = SimpleNamespace(max_unrecoverable_errors=max_errors)
        self.current_agent = None

    def say(self, text, **kw):
        self.said.append(text)

    def shutdown(self, drain=False):
        self.shut = True


def make(node, items=(), max_errors=3, staff_answer=False):
    deps = SimpleNamespace(call_id="k1", lines=lines.for_channel("voice"), failures=LlmFailures(), fault=None, fault_hold=True,
                           end_reason="", end_hint="", mode="active", staff=None, pump=None, engine=None)
    session = FakeSession(deps, max_errors)
    asked = []
    agent = SimpleNamespace(session=session, label="front_door", _cold_prompt=False, _caller_data_now=lambda ctx: "")

    def sampled(ctx, tools, ms, sampling):
        asked.append(1)
        return node()
    agent._sampled_node = sampled
    agent._turn_wall = lambda *a: SynapseAgent._turn_wall(agent, *a)
    agent._slow_line = lambda d: SynapseAgent._slow_line(agent, d)
    agent._fault_line = lambda d: SynapseAgent._fault_line(agent, d)
    ctx = SimpleNamespace(items=list(items), get_by_id=lambda _i: None)
    return agent, deps, session, ctx, asked


async def run(agent, ctx):
    return [c async for c in SynapseAgent._model_stream(agent, ctx, [], None, [], sampling={"t": 1})]


def test_slow_drip_is_cut_at_the_wall(monkeypatch, clock_bound):
    monkeypatch.setattr(base, "TURN_WALL_S", 0.6)  # 60 s scaled 1:100; the drip is one token per 0.2 s (20 s)
    monkeypatch.setattr(base, "FIRST_TOKEN_DEADLINE", 0.5)
    rows = []
    monkeypatch.setattr(base, "audit_rows", lambda *a, **k: rows.append(a[2]))
    monkeypatch.setattr(base, "keep_reply", lambda s: None)

    async def drip():
        while True:
            await asyncio.sleep(0.2)
            yield "word "
    agent, deps, session, ctx, _ = make(drip)

    async def go():
        t = asyncio.get_running_loop().time()
        out = await run(agent, ctx)
        return out, asyncio.get_running_loop().time() - t
    out, took = asyncio.run(go())
    assert took > 0.5 and deps.failures.streak == 1
    assert len(out) == 1 and "trouble" in out[0]  # the half sentence is held back: the caller hears one apology line, not silence
    assert not clock_bound or took < 1.0
    assert rows == [[("turn.model", "error", "turn_wall")]]


def test_wall_streak_hands_the_call_to_a_person(monkeypatch):
    monkeypatch.setattr(base, "TURN_WALL_S", 0.3)
    handed = []
    monkeypatch.setattr(base, "keep_reply", lambda s: None)
    monkeypatch.setattr(base, "audit_rows", lambda *a, **k: None)
    monkeypatch.setattr(base, "start_fault_handoff", lambda deps, s, said: handed.append(said))

    async def never():
        await asyncio.sleep(3600)
        yield "x"
    agent, deps, session, ctx, _ = make(never, max_errors=2)
    deps.failures.streak = 1
    asyncio.run(run(agent, ctx))
    assert handed == [False]  # fault_hold: the handoff waits, the line is not said now


def test_repeat_with_nobody_says_the_line_then_ends_and_never_asks_the_model(monkeypatch):
    rows = []
    monkeypatch.setattr(base, "audit_rows", lambda *a, **k: rows.append(a[2]))

    async def nobody(*a, **k):
        return False
    monkeypatch.setattr(base, "hand_to_person", nobody)

    async def tokens():
        yield "hi"
    agent, deps, session, ctx, asked = make(tokens, items=[fc("verify_caller", '{"a":1}', i) for i in range(8)])
    assert asyncio.run(run(agent, ctx)) == [lines.LOOP_STUCK] and not asked
    assert asyncio.run(run(agent, ctx)) == [] and not asked
    assert session.said == [lines.LOOP_END] and session.shut and deps.end_reason == "no_colleague"
    assert rows[-1] == [("turn.loop", "error", "loop")]


def test_repeat_with_a_person_coming_goes_on(monkeypatch):
    monkeypatch.setattr(base, "audit_rows", lambda *a, **k: None)

    async def yes(*a, **k):
        return True
    monkeypatch.setattr(base, "hand_to_person", yes)

    async def tokens():
        yield "hi"
    agent, deps, session, ctx, asked = make(tokens, items=[fc("verify_caller", "{}", i) for i in range(4)])
    assert asyncio.run(run(agent, ctx)) == []
    assert asyncio.run(run(agent, ctx)) == ["hi"] and asked and not session.shut


def test_tool_cap_offers_only_the_way_to_a_person_and_the_way_out(monkeypatch):
    rows = []
    monkeypatch.setattr(base, "audit_rows", lambda *a, **k: rows.append(a[2]))
    monkeypatch.setattr(base, "TOOL_MAX_CALLS", 5)
    agent, deps, session, ctx, _ = make(lambda: None, items=[fc("lookup", f'{{"n":{i}}}', i) for i in range(4)])
    tools = [SimpleNamespace(id=i) for i in ("lookup", "request_human", "end_call")]
    cap = lambda: [t.id for t in SynapseAgent._cap_tools(agent, ctx, tools)]  # noqa: E731
    assert cap() == ["lookup", "request_human", "end_call"] and not rows
    ctx.items.append(fc("lookup", '{"n":9}', 9))
    assert cap() == ["request_human", "end_call"] and cap() == ["request_human", "end_call"]
    assert rows == [[("tool_refused", "refused", "tool call limit")]]  # audited once
