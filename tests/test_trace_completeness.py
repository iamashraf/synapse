"""Trace-completeness canary: a scripted call, run through the real emitters with no monkeypatched global tracer, must export
every demo-moment span with its call id and nothing that carries what was said. scripts/check_trace_completeness.py is the
same check against a live Langfuse."""
import asyncio
import contextlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from livekit.agents import StopResponse
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

import synapse.tracing as tracing
from synapse.memory import extract
from synapse.tracing import CallSpanProcessor, MaskingExporter, emit_span, use_moments
from synapse.workers import flow_direct, lines
from synapse.workers.base import timed_tool
from synapse.workers.common import TurnEvidence, job_pins
from test_escalation_engine import CALL, Env, Hooks

EXPECTED = {"handoff", "turn.cost", "tool.call", "filler", "escalation.move", "escalation.route", "flow.transition"}
SECRET = "my pin is 4821"
ALLOWED = tracing.SPAN_KEYS | {tracing.LF_INPUT, tracing.LF_OUTPUT, "langfuse.session.id", "gen_ai.conversation.id", "synapse.flow.step", "synapse.flow.event",
                               "synapse.flow.via", "synapse.call_id", "synapse.ops", "synapse.ms", "langfuse.observation.type", tracing.AGENT_KEY}


def provider_into(mem):
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(MaskingExporter(mem)))
    return provider


@pytest.fixture
def exported(monkeypatch):
    mem = InMemorySpanExporter()
    provider = provider_into(mem)
    use_moments(provider)
    monkeypatch.setattr(flow_direct, "tracer", provider.get_tracer("livekit"))
    yield mem
    use_moments(None)


def test_no_moment_span_without_use_moments():
    use_moments(None)
    emit_span("handoff", {"synapse.handoff.to": "lost_card"}, CALL)


def test_a_scripted_call_exports_every_moment_span(exported, tmp_path):
    emit_span("handoff", {"synapse.handoff.from": "front_door", "synapse.handoff.to": "lost_card"}, CALL)
    lines.filler_source(SimpleNamespace(filler_fired=0, call_id=CALL), True, 0.6)(0)
    TurnEvidence()._metric(SimpleNamespace(type="llm_metrics", ttft=0.5, cancelled=False, prompt_tokens=1000,
                                           prompt_cached_tokens=0, cache_creation_tokens=0, completion_tokens=100))
    emit_span("tool.call", {"synapse.tool.name": "lookup_crm", "synapse.tool.outcome": "success", "synapse.tool.latency_s": 0.1}, CALL)
    env = Env(tmp_path / "e.db", hooks=Hooks())
    env.sign_in("u1")
    env.store.set_setting("routing_mode", 1)
    env.trigger()
    env.eng.tick()
    view = SimpleNamespace(agent="lost_card", flow="lost_card_line", version="v002", step="front")
    flow_direct.DirectEngine._trace(SimpleNamespace(client=SimpleNamespace(call_id=CALL), view=view, name="langgraph"), "start", "start")

    spans = exported.get_finished_spans()
    assert EXPECTED <= {s.name for s in spans}, EXPECTED - {s.name for s in spans}
    (moved,) = [s for s in spans if s.name == "flow.transition"]
    assert moved.attributes["synapse.flow.engine"] == "langgraph"
    for s in spans:
        if s.name == "turn.cost":
            continue
        assert s.attributes.get("langfuse.session.id") == CALL, s.name
        assert set(s.attributes) <= ALLOWED, (s.name, set(s.attributes) - ALLOWED)
        assert "4821" not in repr(dict(s.attributes))


def test_memory_extract_span_exports_under_the_calls_root_or_not_at_all():
    """The job carries the call's root (memory kept call-state's traceparent): the span hangs on it. A job without one
    exports nothing, never a trace of its own."""
    tp = f"00-{'b' * 32}-{'c' * 16}-01"

    class Http:
        def __init__(self, job):
            self.job = job

        def post(self, path, payload=None):
            return {"call_id": "a" * 32, "lease": "l", "transcript": f"caller: {SECRET}", "facts": []} | self.job if path == "/jobs/claim" else {}
    mem = InMemorySpanExporter()
    tracer = provider_into(mem).get_tracer("synapse.memory")
    for job in ({}, {"traceparent": None}, {"traceparent": "00-" + "0" * 32 + "-" + "c" * 16 + "-01"}, {"traceparent": tp[:-2] + "00"}):
        extract.run_once(Http(job), lambda messages: json.dumps({"ops": []}), tracer=tracer)
    assert mem.get_finished_spans() == ()
    extract.run_once(Http({"traceparent": tp}), lambda messages: json.dumps({"ops": []}), tracer=tracer)
    (s,) = mem.get_finished_spans()
    assert s.name == "memory.extract" and s.parent is not None and (format(s.context.trace_id, "032x"), format(s.parent.span_id, "016x")) == ("b" * 32, "c" * 16)
    assert s.attributes["langfuse.session.id"] == "a" * 32 and "4821" not in repr(dict(s.attributes))


def test_agent_spans_carry_the_prompt_pin_and_flow_version():
    mem = InMemorySpanExporter()
    proc = SimpleNamespace(userdata={"synapse_flow": "lost_card_line@v002", "synapse_flow_engine": "direct"})
    provider = TracerProvider()
    provider.add_span_processor(CallSpanProcessor(lambda: (CALL, "supervisor"), lambda agent: job_pins(proc, agent)))
    provider.add_span_processor(SimpleSpanProcessor(MaskingExporter(mem)))
    with provider.get_tracer("t").start_as_current_span("agent_turn"):
        pass
    (a,) = [dict(s.attributes) for s in mem.get_finished_spans()]
    assert a["synapse.prompt.id"] == "supervisor" and a["synapse.prompt.version"].startswith("v") and len(a["synapse.prompt.sha"]) == 64
    assert a["synapse.flow"] == "lost_card_line@v002" and a["langfuse.session.id"] == CALL
    assert a["synapse.flow.engine"] == "direct"


def test_a_bad_pin_value_is_withheld_not_exported():
    mem = InMemorySpanExporter()
    with provider_into(mem).get_tracer("t").start_as_current_span("x") as sp:
        sp.set_attributes({"synapse.prompt.version": SECRET, "synapse.prompt.sha": "4111111111111111", "synapse.flow": SECRET,
                           "synapse.flow.engine": SECRET})
    a = mem.get_finished_spans()[0].attributes
    assert all(a[k] == tracing.WITHHELD for k in ("synapse.prompt.version", "synapse.prompt.sha", "synapse.flow", "synapse.flow.engine"))


def test_each_model_request_is_priced_once():
    """livekit opens llm_node, llm_request and llm_request_run per request; only llm_request may stay a generation with usage."""
    mem = InMemorySpanExporter()
    t = provider_into(mem).get_tracer("t")
    usage = {"gen_ai.request.model": "claude-x", "gen_ai.usage.input_tokens": 10, "gen_ai.usage.output_tokens": 5,
             "langfuse.observation.type": "generation", "gen_ai.response.id": "msg_1"}
    for name in ("llm_node", "llm_request", "llm_request_run", "summarise"):
        with t.start_as_current_span(name, attributes=usage):
            pass
    got = {s.name: dict(s.attributes) for s in mem.get_finished_spans()}
    assert sorted(n for n, a in got.items() if "gen_ai.usage.input_tokens" in a) == ["llm_request", "summarise"]
    assert got["llm_node"]["langfuse.observation.type"] == "span" and "gen_ai.request.model" not in got["llm_request_run"]


def test_export_failure_is_logged(caplog):
    class Down(InMemorySpanExporter):
        def export(self, spans):
            return tracing.SpanExportResult.FAILURE
    with caplog.at_level("ERROR", logger="synapse.tracing"), provider_into(Down()).get_tracer("t").start_as_current_span("x"):
        pass
    assert "spans dropped" in caplog.text


def test_a_free_local_voice_model_request_is_priced_at_zero_not_blank():
    from synapse.providers.config import load_config
    from synapse.providers.registry import Providers, free_models
    free = free_models(Providers(load_config(Path(__file__).parents[1] / "deploy" / "providers.local.toml", env={})))
    assert free, "the local profile names at least one free model"
    mem = InMemorySpanExporter()
    t = provider_into(mem).get_tracer("t")
    tracing.use_free_models(free)
    try:
        for model in (next(iter(free)), "claude-x"):
            with t.start_as_current_span("llm_request", attributes={"gen_ai.request.model": model}):
                pass
    finally:
        tracing.use_free_models(())
    local, cloud = (dict(s.attributes) for s in mem.get_finished_spans())
    assert local["langfuse.observation.cost_details"] == '{"input": 0, "output": 0, "total": 0}'
    assert "langfuse.observation.cost_details" not in cloud


def test_a_builtin_tool_emits_a_tool_call_span(exported):
    async def list_cards(host, context):
        return "4929 secret"

    async def request_freeze(host, context):
        raise StopResponse()

    async def check_balance(host, context):
        raise RuntimeError(SECRET)

    ctx = SimpleNamespace(userdata=SimpleNamespace(call_id=CALL, evidence=TurnEvidence()))
    for fn in (list_cards, request_freeze, check_balance):
        with contextlib.suppress(StopResponse, RuntimeError):
            asyncio.run(timed_tool(fn)(None, ctx))
    got = [dict(s.attributes) for s in exported.get_finished_spans() if s.name == "tool.call"]
    assert [(g["synapse.tool.name"], g["synapse.tool.kind"], g["synapse.tool.outcome"]) for g in got] == [
        ("list_cards", "lookup", "ok"), ("request_freeze", "bank_action", "ok"), ("check_balance", "lookup", "error")]
    assert all(g["langfuse.session.id"] == CALL and g["synapse.tool.latency_s"] >= 0 for g in got)
    assert "4929" not in str(got) and "4821" not in str(got)
