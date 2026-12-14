import asyncio
import json
import logging
from types import SimpleNamespace

import pytest
from opentelemetry import context as otel_context

from synapse.workers import agent
from synapse.workers.common import adopt_call_trace, parse_traceparent
from tests.session_harness import fake_job_ctx

TRACE, SPAN = "4bf92f3577b34da6a3ce929d0e0e4736", "00f067aa0ba902b7"
TP = f"00-{TRACE}-{SPAN}-01"


def ctx_with(meta):
    return SimpleNamespace(job=SimpleNamespace(metadata=meta, agent_name="agent"))


def meta(tp):
    return json.dumps({"call_id": "c1", "worker_token": "WT-SECRET", "traceparent": tp})


def test_well_formed_traceparent_is_returned():
    assert parse_traceparent(ctx_with(meta(TP))) == TP


@pytest.mark.parametrize("bad", [
    TP + "0", TP[:-1], TP.upper(), f"00-{'0' * 32}-{SPAN}-01", f"00-{TRACE}-{'0' * 16}-01", f"01-{TRACE}-{SPAN}-01",
    f" {TP}", f"{TP}\n", 7, None, ["x"], ""])
def test_malformed_traceparent_is_none(bad):
    assert parse_traceparent(ctx_with(meta(bad))) is None


@pytest.mark.parametrize("raw", ["", "not json", "[]", "null", "{}", '{"call_id": "c1"}', None])
def test_unusable_metadata_is_none(raw):
    assert parse_traceparent(ctx_with(raw)) is None


def test_span_nests_under_the_call_trace(mem):
    provider, exp = mem
    tracer = provider.get_tracer("t")

    def run():
        adopt_call_trace(ctx_with(meta(TP)))
        with tracer.start_as_current_span("session") as s:
            with tracer.start_as_current_span("child"):
                pass
        return s

    s = otel_context.get_current()
    import contextvars
    contextvars.copy_context().run(run)
    spans = {x.name: x for x in exp.get_finished_spans()}
    assert format(spans["session"].context.trace_id, "032x") == TRACE
    assert format(spans["session"].parent.span_id, "016x") == SPAN
    assert spans["child"].context.trace_id == spans["session"].context.trace_id
    assert otel_context.get_current() is s


@pytest.mark.parametrize("raw", ["not json", "{}", meta(TP.upper()), meta(f"00-{'0' * 32}-{SPAN}-01")])
def test_bad_traceparent_leaves_a_fresh_root(mem, raw):
    provider, exp = mem

    def run():
        adopt_call_trace(ctx_with(raw))
        provider.get_tracer("t").start_span("session").end()

    import contextvars
    contextvars.copy_context().run(run)
    (span,) = exp.get_finished_spans()
    assert span.parent is None and format(span.context.trace_id, "032x") != TRACE


def test_nothing_secret_is_logged(caplog):
    caplog.set_level(logging.DEBUG)
    import contextvars
    contextvars.copy_context().run(lambda: (adopt_call_trace(ctx_with(meta(TP))), adopt_call_trace(ctx_with(meta("bad")))))
    assert "WT-SECRET" not in caplog.text and TRACE not in caplog.text


def test_entrypoint_adopts_the_trace_before_the_session_starts(monkeypatch, mem):
    provider, exp = mem
    ctx = fake_job_ctx(monkeypatch, participant=None)
    ctx.job.metadata = meta(TP)
    monkeypatch.setattr(agent, "CALLER_JOIN_TIMEOUT", 0.05)
    inner = ctx.wait_for_participant

    async def wait(identity=None):
        provider.get_tracer("t").start_span("agent_session").end()
        return await inner(identity)
    ctx.wait_for_participant = wait
    asyncio.run(agent.entrypoint(ctx))
    (span,) = exp.get_finished_spans()
    assert format(span.context.trace_id, "032x") == TRACE and format(span.parent.span_id, "016x") == SPAN


@pytest.mark.parametrize("bad", [
    f"00-{'٠' * 32}-{SPAN}-01", f"00-{TRACE}-{'٠' * 16}-01", f"00-{TRACE}-{SPAN}-٠١",
    f"00-{'０' * 32}-{SPAN}-01", f"00-{TRACE}-{'０' * 16}-01", f"00-{TRACE}-{SPAN}-０１",
    f"00-{'ａ' * 32}-{SPAN}-01", f"00-{TRACE}-{'ａ' * 16}-01", f"00-{TRACE}-{SPAN}-ａ１", "００" + TP[2:],
    f"00-{TRACE[:-1]}é-{SPAN}-01"])
def test_non_ascii_digits_are_refused(bad):
    assert parse_traceparent(ctx_with(meta(bad))) is None


def test_an_unsampled_parent_stays_unsampled_and_the_job_exports_nothing():
    """The parent's flag stands, as in memory.extract: a -00 root was never exported, so UNDER_CALL drops the job's spans
    instead of hanging them on a root Langfuse never got."""
    import contextvars

    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

    from synapse.tracing import UNDER_CALL
    unsampled = f"00-{TRACE}-{SPAN}-00"
    assert parse_traceparent(ctx_with(meta(unsampled))) == unsampled
    exp, provider = InMemorySpanExporter(), TracerProvider(sampler=UNDER_CALL)
    provider.add_span_processor(SimpleSpanProcessor(exp))

    def run(tp):
        adopt_call_trace(ctx_with(meta(tp)))
        provider.get_tracer("t").start_span("session").end()
    contextvars.copy_context().run(run, unsampled)
    assert exp.get_finished_spans() == ()
    contextvars.copy_context().run(run, TP)
    assert [format(s.context.trace_id, "032x") for s in exp.get_finished_spans()] == [TRACE]


def test_second_adopt_in_another_context_is_legitimate_and_repeat_is_a_no_op(mem):
    provider, exp = mem
    import contextvars

    def run():
        adopt_call_trace(ctx_with(meta(TP)))
        before = otel_context.get_current()
        adopt_call_trace(ctx_with(meta(TP)))
        assert otel_context.get_current() is before
        provider.get_tracer("t").start_span("x").end()
    contextvars.copy_context().run(run)
    contextvars.copy_context().run(run)
    assert {format(s.context.trace_id, "032x") for s in exp.get_finished_spans()} == {TRACE}


def test_shutdown_callback_spans_nest_under_the_call(monkeypatch, mem):
    from tests.session_harness import run_shutdown
    provider, exp = mem
    ctx = fake_job_ctx(monkeypatch, participant=None)
    ctx.job.metadata = meta(TP)
    monkeypatch.setattr(agent, "CALLER_JOIN_TIMEOUT", 0.05)

    async def closed(client, reason="closed"):
        provider.get_tracer("t").start_span("summarise").end()
    monkeypatch.setattr(agent, "report_closed", closed)

    async def go():
        await agent.entrypoint(ctx)
        await asyncio.get_running_loop().create_task(run_shutdown(ctx), context=__import__("contextvars").Context())
    asyncio.run(go())
    (span,) = exp.get_finished_spans()
    assert format(span.context.trace_id, "032x") == TRACE and format(span.parent.span_id, "016x") == SPAN
