"""Every text bound for Langfuse passes the guard's mask library (email, sort code, phone, NI number) as well as the digit chain."""
import pytest
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from synapse.callstate.scores import Score, langfuse_body
from synapse.tracing import MaskingExporter, mask_text

CASES = ["Mail bob@example.com now", "sort code 12-34-56 ok", "ring 07911 123456 ok", "NI is QQ 12 34 56 C ok"]
SECRETS = ["bob@example.com", "12-34-56", "07911 123456", "QQ 12 34 56 C"]


@pytest.mark.parametrize("text,secret", list(zip(CASES, SECRETS)))
def test_mask_text_applies_library(text, secret):
    assert secret not in mask_text(text)


def test_mask_text_keeps_plain_words():
    assert mask_text("hello there, the balance is fine") == "hello there, the balance is fine"


def test_model_input_span_attribute_and_tool_args_masked():
    inner = InMemorySpanExporter()
    p = TracerProvider()
    p.add_span_processor(SimpleSpanProcessor(MaskingExporter(inner)))
    with p.get_tracer("t").start_as_current_span("llm_request") as s:
        s.set_attribute("gen_ai.input.messages", '[{"role":"user","content":"mail bob@example.com"}]')
        s.set_attribute("lk.function_tool.arguments", '{"to": "bob@example.com"}')
        s.add_event("gen_ai.user.message", {"content": "bob@example.com"})
    out = inner.get_finished_spans()[0]
    text = str(dict(out.attributes)) + str([dict(e.attributes) for e in out.events])
    assert "bob@example.com" not in text


def test_score_comment_masked():
    s = Score("c" * 32, 1, "quality", "1", None, "mail bob@example.com")
    assert "bob@example.com" not in langfuse_body(s)["comment"]
