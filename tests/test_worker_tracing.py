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


def job_ctx(meta, userdata=None):
    return SimpleNamespace(job=SimpleNamespace(metadata=meta, agent_name="agent"), proc=SimpleNamespace(userdata=userdata or {}))


def test_job_call_reads_only_call_id():
    ctx = job_ctx(json.dumps({"call_id": "c1", "worker_token": "WT-SECRET"}))
    assert job_call(ctx) == ("c1", "agent")
    assert "WT-SECRET" not in repr(job_call(ctx))


def test_job_call_reports_the_active_agent():
    ctx = job_ctx(json.dumps({"call_id": "c1", "worker_token": "t"}), {"synapse_agent": "lost_card"})
    assert job_call(ctx) == ("c1", "lost_card")


@pytest.mark.parametrize("meta", ["", "not json", "{}", '{"worker_token": "x"}', "[]"])
def test_job_call_bad_metadata_is_none(meta):
    assert job_call(job_ctx(meta)) is None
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
    provider.add_span_processor(CallSpanProcessor(lambda: ("c1", "lost_card")))
    set_tracer_provider(provider, allow_pii=True)

    class FakeAnthropic:
        def __init__(self, **kw):
            self.messages = SimpleNamespace(create=self.create)

        async def create(self, **kw):
            return SimpleNamespace(content=[SimpleNamespace(type="text", text="Caller lost a card.")],
                                   usage=SimpleNamespace(input_tokens=50, output_tokens=20, cache_read_input_tokens=30,
                                                         cache_creation_input_tokens=10))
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
    assert a["gen_ai.usage.cache_read_input_tokens"] == 30 and a["gen_ai.usage.cache_creation_input_tokens"] == 10
    assert a["gen_ai.agent.name"] == "summariser"
    assert "Caller lost a card." not in json.dumps(dict(a))


def test_flush_job_without_provider_is_a_no_op():
    asyncio.run(flush_job(SimpleNamespace(proc=SimpleNamespace(userdata={}))))


def test_flush_job_flushes_the_provider():
    exp = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(BatchSpanProcessor(exp, schedule_delay_millis=60000))
    provider.get_tracer("t").start_span("s").end()
    assert len(exp.get_finished_spans()) == 0
    asyncio.run(flush_job(SimpleNamespace(proc=SimpleNamespace(userdata={"tracer_provider": provider}))))
    assert len(exp.get_finished_spans()) == 1


def test_summarise_failure_records_exception_type_only(monkeypatch, livekit_tracer, mem):
    import anthropic
    from livekit.agents.telemetry import set_tracer_provider

    provider, exp = mem
    set_tracer_provider(provider, allow_pii=True)

    class Boom:
        def __init__(self, **kw):
            self.messages = SimpleNamespace(create=self.create)

        async def create(self, **kw):
            raise RuntimeError("caller said my pin is 4821")
    monkeypatch.setattr(anthropic, "AsyncAnthropic", Boom)

    class FakeMemory:
        call_id = "c1"

        async def save(self, kind, text):
            pass
    session = SimpleNamespace(history=SimpleNamespace(messages=lambda: [SimpleNamespace(role="user", text_content="hi")]))
    asyncio.run(save_call_memory(session, FakeMemory()))
    s = next(s for s in exp.get_finished_spans() if s.name == "summarise")
    assert s.status.description == "RuntimeError" and len(s.events) == 0


def test_shutdown_flushes_even_when_close_fails(monkeypatch):
    from session_harness import fake_job_ctx, run_shutdown

    from synapse.workers import agent
    ctx = fake_job_ctx(monkeypatch, aclose_raises=True)

    async def go():
        await agent.entrypoint(ctx)
        with pytest.raises(RuntimeError, match="close failed"):
            await run_shutdown(ctx)
    asyncio.run(go())
    assert ctx.flushed


def test_the_agent_header_and_span_label_follow_the_active_agent(tmp_path):
    from session_harness import harness

    from fake_llm import call
    h = harness(tmp_path, verified=True, responses=[call("I lost my card", "transfer", target="lost_card")])
    assert h.deps.client._http.headers["X-Synapse-Agent"] == "front_door"
    h.run("I lost my card")
    assert h.deps.client._http.headers["X-Synapse-Agent"] == "lost_card" and h.deps.memory is not None


def test_closed_report_carries_agent_and_trace_headers(mem):
    seen = []
    t = httpx.MockTransport(lambda r: (seen.append(r), httpx.Response(200, json={"state": "ended"}))[1])
    provider, _ = mem
    with provider.get_tracer("t").start_as_current_span("shutdown"):
        c = CallStateClient("c1", "tok", agent="front_door", base_url="http://x", transport=t)
        asyncio.run(c.closed())
    r = seen[0]
    assert (r.method, r.url.path) == ("POST", "/calls/c1/closed")
    assert r.headers["X-Synapse-Agent"] == "front_door" and "traceparent" in r.headers
    assert r.headers["Authorization"] == "Bearer tok"
