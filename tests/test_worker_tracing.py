import asyncio
import json
from types import SimpleNamespace

import httpx
import pytest
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from synapse.tracing import CallSpanProcessor
from synapse.workers.common import CallStateClient, MemoryClient, flush_job, job_call, save_call_memory, setup_tracing


def test_job_call_reads_only_call_id():
    ctx = SimpleNamespace(job=SimpleNamespace(metadata=json.dumps({"call_id": "c1", "worker_token": "WT-SECRET"}),
                                              agent_name="lost_card"))
    assert job_call(ctx) == ("c1", "lost_card")
    assert "WT-SECRET" not in repr(job_call(ctx))


@pytest.mark.parametrize("meta", ["", "not json", "{}", '{"worker_token": "x"}', "[]"])
def test_job_call_bad_metadata_is_none(meta):
    assert job_call(SimpleNamespace(job=SimpleNamespace(metadata=meta, agent_name="front_door"))) is None
    assert job_call(None) is None


def test_setup_tracing_off_without_endpoint(monkeypatch):
    monkeypatch.delenv("LANGFUSE_HOST", raising=False)
    proc = SimpleNamespace(userdata={})
    setup_tracing(proc)
    assert "tracer_provider" not in proc.userdata


@pytest.mark.parametrize("cls", [CallStateClient, MemoryClient])
def test_clients_send_agent_and_trace_headers(mem, cls):
    seen = []
    t = httpx.MockTransport(lambda r: (seen.append(r.headers), httpx.Response(200, json={"state": "unverified", "entries": []}))[1])
    provider, _ = mem
    with provider.get_tracer("t").start_as_current_span("tool"):
        c = cls("c1", "tok", agent="lost_card", base_url="http://x", transport=t)
        asyncio.run(c.get_state() if cls is CallStateClient else c.recall("q"))
    assert seen[0]["X-Synapse-Agent"] == "lost_card" and "traceparent" in seen[0]


def test_summary_span_has_usage_and_summariser_agent(monkeypatch, livekit_tracer, mem):
    import anthropic
    from livekit.agents.telemetry import set_tracer_provider

    provider, exp = mem
    provider.add_span_processor(CallSpanProcessor(lambda: ("c1", "lost_card")))  # stamps at start, before export at end
    set_tracer_provider(provider, allow_pii=True)

    class FakeAnthropic:
        def __init__(self, **kw):
            self.messages = SimpleNamespace(create=self.create)

        async def create(self, **kw):
            return SimpleNamespace(content=[SimpleNamespace(type="text", text="Caller lost a card.")],
                                   usage=SimpleNamespace(input_tokens=50, output_tokens=20))
    monkeypatch.setattr(anthropic, "AsyncAnthropic", FakeAnthropic)
    saved = []

    class FakeMemory:
        call_id = "c1"

        async def save(self, kind, text):
            saved.append(kind)
    session = SimpleNamespace(history=SimpleNamespace(messages=lambda: [
        SimpleNamespace(role="user", text_content="I lost my card"),
        SimpleNamespace(role="assistant", text_content="I can help")]))
    asyncio.run(save_call_memory(session, FakeMemory()))
    assert saved == ["transcript", "summary"]
    a = next(s for s in exp.get_finished_spans() if s.name == "summarise").attributes
    assert a["langfuse.observation.metadata.agent"] == "summariser" and a["langfuse.session.id"] == "c1"
    assert a["gen_ai.usage.input_tokens"] == 50 and a["gen_ai.usage.output_tokens"] == 20
    assert "Caller lost a card." not in json.dumps(dict(a))


def test_flush_job_without_provider_is_a_no_op():
    asyncio.run(flush_job(SimpleNamespace(proc=SimpleNamespace(userdata={}))))


def test_flush_job_flushes_the_provider():
    exp = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(BatchSpanProcessor(exp, schedule_delay_millis=60000))
    provider.get_tracer("t").start_span("s").end()
    assert len(exp.get_finished_spans()) == 0  # still queued
    asyncio.run(flush_job(SimpleNamespace(proc=SimpleNamespace(userdata={"tracer_provider": provider}))))
    assert len(exp.get_finished_spans()) == 1
