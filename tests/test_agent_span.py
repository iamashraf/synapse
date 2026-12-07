"""Each agent's stay on a call is one span, from on_enter to on_exit: invoke_agent with gen_ai.agent.name, exported as
written (allow-listed keys), never a generation (no usage or model), so no request is priced twice. Scripted model."""
import pytest
from fake_llm import call
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from session_harness import harness

from livekit.agents.telemetry import set_tracer_provider
from synapse.tracing import MaskingExporter


@pytest.fixture
def exported(livekit_tracer):
    inner = InMemorySpanExporter()
    p = TracerProvider()
    p.add_span_processor(SimpleSpanProcessor(MaskingExporter(inner)))
    set_tracer_provider(p, allow_pii=True)
    return inner


def test_an_agent_that_hands_off_ends_its_span_with_its_name(tmp_path, exported):
    h = harness(tmp_path, responses=[call("I lost my card", "transfer", target="lost_card", reason="caller_need")],
                verified=True, stop_at_handoff=True)
    h.run("I lost my card")
    assert type(h.session.current_agent).__name__ == "LostCard"
    (span,) = [s for s in exported.get_finished_spans() if s.name == "invoke_agent front_door"]
    a = span.attributes
    assert (a["gen_ai.operation.name"], a["gen_ai.agent.name"], a["langfuse.observation.type"]) == ("invoke_agent", "front_door", "agent")
    assert not any(k.startswith(("gen_ai.usage.", "gen_ai.request.")) for k in a)


def test_ending_the_span_twice_is_harmless(tmp_path, exported):
    h = harness(tmp_path)
    agent = h.session.current_agent
    agent.end_agent_span()
    agent.end_agent_span()
    assert [s.name for s in exported.get_finished_spans()].count("invoke_agent front_door") == 1
