"""Span attributes of a graph node run (graphhost.NodeRecord.span_attributes): ids, a closed status and numbers pass the
allowlist; a wrong shape is dropped or withheld; the state delta never rides a span; tool results keep their rule."""
import pytest

import synapse.tracing as tracing
from opentelemetry import trace
from synapse.callstate.graphhost import NodeRecord
from synapse.tracing import emit_span
from test_moment_spans import CALL, SECRET, named, spans  # noqa: F401  (spans is a fixture)

RECORD = NodeRecord("call-1", "lost_card__wait", "lost_card", "", 4, {"event": "timeout", "v__card_kind": "credit"},
                    "waiting", "2026-12-06T10:00:00+00:00", "2026-12-06T10:00:00.002+00:00", 2.0, agent="lost_card",
                    tool=None)


def test_a_node_record_exports_its_ids_status_and_numbers_only(spans):
    attrs = RECORD.span_attributes()
    assert attrs == {"synapse.flow.node": "lost_card__wait", "synapse.flow.node_status": "waiting",
                     "synapse.flow.node_ms": 2.0, "synapse.flow.lg_step": 4, "synapse.flow.agent": "lost_card"}
    emit_span("flow.node", attrs, CALL)
    (s,) = named(spans, "flow.node")
    assert {k: v for k, v in s.attributes.items() if k.startswith("synapse.")} == attrs
    assert "credit" not in repr(dict(s.attributes)) and "timeout" not in repr(dict(s.attributes))


@pytest.mark.parametrize("bad", [{"synapse.flow.node": SECRET}, {"synapse.flow.node": "lost_card"},
                                 {"synapse.flow.node_status": "crashed"}, {"synapse.flow.node_ms": -1.0},
                                 {"synapse.flow.node_ms": float("nan")}, {"synapse.flow.lg_step": "4"},
                                 {"synapse.flow.agent": SECRET}, {"synapse.flow.delta": SECRET}])
def test_a_wrong_shape_or_an_unlisted_flow_key_never_leaves_as_given(spans, bad):
    emit_span("flow.node", bad)
    assert not named(spans, "flow.node")[0].attributes
    with trace.get_tracer("x").start_as_current_span("raw") as sp:
        sp.set_attributes(bad)
    ((key, value),) = bad.items()
    out = named(spans, "raw")[0].attributes[key]
    assert out != value and "4821" not in str(out)


@pytest.mark.parametrize("tool,shown", [("crm_lookup", False), (None, False), ("pub_tool", True)])
def test_tool_results_stay_withheld_unless_public_beside_node_attributes(spans, monkeypatch, tool, shown):
    monkeypatch.setattr(tracing, "_public", frozenset({"pub_tool"}))
    with trace.get_tracer("x").start_as_current_span("raw") as sp:
        sp.set_attributes(RECORD.span_attributes() | {"gen_ai.tool.call.result": "balance shown"}
                          | ({"gen_ai.tool.name": tool} if tool else {}))
    a = named(spans, "raw")[0].attributes
    assert (a["gen_ai.tool.call.result"] != tracing.WITHHELD) is shown
    assert a["synapse.flow.node"] == "lost_card__wait" and a["synapse.flow.node_ms"] == 2.0


PROMPTED = RECORD.span_attributes() | {"synapse.flow.model": "claude-haiku-5-5", "synapse.prompt.id": "lost_card",
                                       "synapse.prompt.version": "v009", "synapse.prompt.sha": "a" * 64}


def test_a_node_span_keeps_the_prompt_pin_and_the_model_unchanged_through_the_real_filter(spans):
    """B2.2: an agent node's span names the prompt version and hash and the model (graphexec adds them); the moment
    allowlist keeps them as written and drops a wrong shape."""
    emit_span("flow.node", PROMPTED, CALL)
    (s,) = named(spans, "flow.node")
    assert {k: v for k, v in s.attributes.items() if k.startswith("synapse.")} == PROMPTED
    emit_span("flow.node", {"synapse.flow.model": "x" * 200, "synapse.prompt.sha": "short"}, CALL)
    assert not {k for k in named(spans, "flow.node")[1].attributes if k.startswith("synapse.")}


def test_the_ops_otel_path_keeps_the_node_keys_and_masks_nothing_in_them():
    from synapse import otel
    for k, v in PROMPTED.items():
        assert otel._allowed(k, v), k
    assert not otel._allowed("synapse.flow.delta", "v__card_kind=credit")
    assert not otel._allowed("synapse.prompt.sha", "4821" * 4)  # a hash key takes 64 hex only: it is exported unmasked
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
    inner = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(otel.AllowListExporter(inner, Resource.create({}))))
    with provider.get_tracer("x").start_as_current_span("flow.node") as sp:
        sp.set_attributes(PROMPTED)
    (out,) = inner.get_finished_spans()
    assert {k: out.attributes[k] for k in PROMPTED} == PROMPTED  # the sha and the model id leave as written
