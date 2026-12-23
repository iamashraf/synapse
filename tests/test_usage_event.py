"""UsageEvent, UsageScope and emit: one counts-and-ids record per model request (docs: risk-containment 4.1)."""
import dataclasses
import json
import threading
from types import SimpleNamespace

import pytest
from livekit.agents.metrics import LLMMetrics

import synapse.usage as u


@pytest.fixture
def events(monkeypatch):
    got: list = []
    monkeypatch.setattr(u, "_SINKS", [got.append])
    return got


def make(**kw):
    base = dict(role="voice", entry="claude", model="claude-haiku-5-5", kind="anthropic-login",
                input=100, cache_read=50, cache_write=10, output=20, seconds=0.5)
    return u.event_of(**{**base, **kw})


def test_cost_is_in_micro_dollars_and_none_when_unpriced():
    p = u.PRICES["claude-haiku-5-5"]
    assert make().cost_micro == round((100 * p.input + 50 * p.cache_read + 10 * p.cache_write + 20 * p.output))
    assert make(model="no-such-model").cost_micro is None


def test_an_event_holds_counts_and_ids_only():
    names = {f.name for f in dataclasses.fields(u.UsageEvent)}
    assert not names & {"text", "content", "messages", "system", "prompt", "reply"}
    marker = "MARKER-caller-words"
    reply = SimpleNamespace(content=[SimpleNamespace(type="text", text=marker)], usage=SimpleNamespace(input_tokens=3, output_tokens=2))
    assert marker not in repr(make(input=reply.usage.input_tokens, output=reply.usage.output_tokens))


def test_an_explicit_turn_beats_the_scopes_turn():
    with u.scoped(turn=3):
        assert make().turn == 3 and make(turn=5).turn == 5


def test_default_scope_is_sandbox_so_an_undeclared_process_fails_safe():
    assert u.current_scope().mode is u.ExecMode.SANDBOX


def test_a_scope_bound_by_one_test_is_gone_for_the_next_part_1():
    u.declare_process(u.ExecMode.LIVE, "agent")   # what a job entrypoint under test does
    u.bind_scope(call_id="leaky")                 # the agent job binds its call id and never resets it


def test_a_scope_bound_by_one_test_is_gone_for_the_next_part_2():
    """Runs after part 1 (file order): the autouse fixture in conftest must have dropped its process mode and bound scope."""
    assert u.current_scope() == u.UsageScope(u.ExecMode.SANDBOX, "unknown")


def test_declare_process_sets_the_mode_and_a_scope_overrides_it(monkeypatch):
    monkeypatch.setattr(u, "_PROCESS", u._PROCESS)
    u.declare_process(u.ExecMode.LIVE, "agent")
    assert u.current_scope() == u.UsageScope(u.ExecMode.LIVE, "agent")
    with u.scoped(call_id="c1"):
        e = make()
        assert (e.mode, e.service, e.call_id) == (u.ExecMode.LIVE, "agent", "c1")
    assert u.current_scope().call_id is None


def test_scope_reaches_a_thread_through_in_scope(events):
    seen = []
    t = threading.Thread(target=lambda: u.in_scope(u.UsageScope(u.ExecMode.SANDBOX, "studio", run_id="r9"), lambda: seen.append(make().run_id)))
    t.start()
    t.join()
    assert seen == ["r9"] and u.current_scope().run_id is None


def test_emit_reaches_every_sink_and_a_failing_sink_never_raises(events, monkeypatch):
    def boom(e):
        raise RuntimeError("down")
    monkeypatch.setattr(u, "_SINKS", [boom, *u._SINKS])
    u.emit(make())
    assert len(events) == 1


def test_record_llm_metrics_emits_an_event_with_ttft_and_the_role(events):
    m = LLMMetrics(label="x", request_id="r", timestamp=0, duration=1.5, ttft=.25, cancelled=False, completion_tokens=7,
                   prompt_tokens=1000, prompt_cached_tokens=600, cache_creation_tokens=100, total_tokens=1007, tokens_per_second=1)
    u.UsageLedger().record_llm_metrics("case-1", m, "claude-haiku-5-5", role="voice", run_id="case-1")
    (e,) = events
    assert (e.role, e.model, e.input, e.cache_read, e.cache_write, e.output) == ("voice", "claude-haiku-5-5", 300, 600, 100, 7)
    assert (e.seconds, e.ttft_s, e.run_id, e.outcome) == (1.5, .25, "case-1", "ok")


def test_a_request_that_produced_no_output_has_no_ttft(events):
    m = LLMMetrics(label="x", request_id="r", timestamp=0, duration=1.5, ttft=-1, cancelled=True, completion_tokens=0,
                   prompt_tokens=10, prompt_cached_tokens=0, cache_creation_tokens=0, total_tokens=10, tokens_per_second=0)
    u.UsageLedger().record_llm_metrics("voice", m)
    assert events[0].ttft_s is None


def test_the_event_serialises_to_json_for_a_sink():
    json.dumps(u.event_json(make()))


def test_bind_scope_reaches_tasks_created_after_it_and_not_a_sibling_context(events):
    import asyncio

    async def job(call):
        u.bind_scope(call_id=call)
        await asyncio.sleep(0)
        return await asyncio.create_task(asyncio.sleep(0, make().call_id))

    async def both():
        return await asyncio.gather(job("c1"), job("c2"))
    assert asyncio.run(both()) == ["c1", "c2"] and u.current_scope().call_id is None
