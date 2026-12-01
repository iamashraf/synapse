"""D1: one model request is one priced generation in the exported trace, however many wrappers sit above the model."""
import asyncio

import pytest
from fake_llm import FakeLLM, say
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from livekit.agents import llm
from livekit.agents.telemetry import set_tracer_provider
from synapse.tracing import MaskingExporter
from synapse.workers.flow_engine import StepGuardLLM
from test_worker_flow_engine import pv  # noqa: F401


@pytest.fixture
def exported():
    inner = InMemorySpanExporter()
    p = TracerProvider()
    p.add_span_processor(SimpleSpanProcessor(MaskingExporter(inner)))
    set_tracer_provider(p, allow_pii=True)
    return inner


def _generations(spans):
    """What Langfuse prices: a span that carries a model or usage."""
    return [s for s in spans if any(k.startswith(("gen_ai.usage.", "gen_ai.request.model", "gen_ai.response.model"))
                                    for k in s.attributes)]


def _request(model) -> None:
    async def run():
        ctx = llm.ChatContext()
        ctx.add_message(role="user", content="hello")
        async with model.chat(chat_ctx=ctx) as stream:
            async for _ in stream:
                pass
        await model.aclose()
    asyncio.run(run())


def test_a_bare_model_request_is_one_generation(exported):
    _request(FakeLLM([say("hello", "hi")], usage=(5, 2)))
    assert [s.name for s in _generations(exported.get_finished_spans())] == ["llm_request"]


def test_the_step_guard_wrapper_adds_no_second_generation(exported):
    _request(StepGuardLLM(FakeLLM([say("hello", "hi")], usage=(5, 2)), lambda: pv("lost_card")))
    gens = _generations(exported.get_finished_spans())
    assert [s.name for s in gens] == ["llm_request"]
    assert gens[0].attributes["gen_ai.usage.input_tokens"] == 5  # priced once, with the usage


def test_the_wrapper_still_reports_usage_to_the_cost_ledger(exported):
    seen = []
    guard = StepGuardLLM(FakeLLM([say("hello", "hi")], usage=(5, 2)), lambda: pv("lost_card"))
    guard.on("metrics_collected", seen.append)
    _request(guard)
    assert [(m.prompt_tokens, m.completion_tokens) for m in seen] == [(5, 2)]
