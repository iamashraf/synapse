"""Demo-moment spans: escalation moves and route, agent handoff, filler. Ids, codes and counts only; an exact-key allowlist."""
import re
from types import SimpleNamespace

import pytest
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

import synapse.tracing as tracing
from synapse.tracing import MaskingExporter, emit_span
from synapse.workers import lines
from test_escalation_engine import CALL, Env, Hooks

SECRET = "my card is 4111 1111 1111 1234 and my pin is 4821"


@pytest.fixture
def spans(monkeypatch):
    inner, raw = InMemorySpanExporter(), InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(MaskingExporter(inner)))
    provider.add_span_processor(SimpleSpanProcessor(raw))
    monkeypatch.setattr(trace, "get_tracer", lambda *a, **k: provider.get_tracer("t"))
    inner.raw = raw
    return inner


def named(spans, name):
    return [s for s in spans.get_finished_spans() if s.name == name]


@pytest.fixture
def env(tmp_path):
    return Env(tmp_path / "e.db", hooks=Hooks())


def test_move_spans_cover_start_offer_decline_accept(env, spans):
    env.sign_in("u1")
    r = env.trigger()
    env.eng.tick()
    env.eng.decline("u1", r.eid)
    env.t += 1
    env.sign_in("u2")
    env.eng.tick()
    env.eng.accept("u2", r.eid)
    got = [(s.attributes["synapse.esc.event"], s.attributes["synapse.esc.state"]) for s in named(spans, "escalation.move")]
    assert got[0] == ("Trigger", "queued") and ("Offer", "offered") in got
    assert ("Decline", "queued") in got and got[-1][0] == "Accept"
    a = named(spans, "escalation.move")[0].attributes
    assert a["synapse.esc.id"] == r.eid and a["synapse.esc.reason"] == "escalation queued" and a["langfuse.session.id"] == CALL


def test_route_span_has_mode_and_registered_reason(env, spans):
    env.sign_in("u1")
    env.store.set_setting("routing_mode", 1)
    env.trigger()
    env.eng.tick()
    (route,) = named(spans, "escalation.route")
    assert route.attributes["synapse.esc.routing_mode"] == 1 and route.attributes["synapse.esc.route_reason"].startswith("route ")


def test_spans_are_children_of_the_current_span(env, spans):
    env.sign_in("u1")
    tracer = trace.get_tracer("x")
    with tracer.start_as_current_span("request") as parent:
        env.trigger()
    move = named(spans, "escalation.move")[0]
    assert move.parent.span_id == parent.get_span_context().span_id


def test_no_free_text_reaches_a_span(spans):
    emit_span("x", {"synapse.esc.event": SECRET, "synapse.esc.reason": SECRET, "synapse.esc.state": "queued",
                    "synapse.esc.extra": "ok", "synapse.handoff.to": SECRET, "synapse.filler.line": SECRET})
    (s,) = named(spans, "x")
    assert dict(s.attributes) == {"synapse.esc.state": "queued"}
    assert "4821" not in repr(spans.raw.get_finished_spans()[0].attributes)


def test_unlisted_synapse_key_is_masked_on_export(spans):
    tracer = trace.get_tracer("x")
    with tracer.start_as_current_span("raw") as sp:
        sp.set_attributes({"synapse.esc.note": SECRET, "synapse.handoff.note": SECRET, "synapse.esc.state": "queued"})
    a = named(spans, "raw")[0].attributes
    assert "4821" not in a["synapse.esc.note"] and "1234" not in a["synapse.handoff.note"] and a["synapse.esc.state"] == "queued"
    assert not tracing._is_content("synapse.esc.state") and tracing._is_content("synapse.esc.note")


def test_handoff_span_attributes(spans):
    emit_span("handoff", {"synapse.handoff.from": "front_door", "synapse.handoff.to": "lost_card"}, CALL)
    (s,) = named(spans, "handoff")
    assert s.attributes["synapse.handoff.from"] == "front_door" and s.attributes["synapse.handoff.to"] == "lost_card"



def test_context_compact_span_carries_counts_and_a_registered_reason(spans):
    emit_span("context.compact", {"synapse.context.reason": "context_budget", "synapse.context.before_tokens": 4321,
                                  "synapse.context.dropped_lines": 12}, CALL)
    emit_span("context.compact", {"synapse.context.reason": "pin 4821", "synapse.context.before_tokens": "4821"}, CALL)
    ok, bad = named(spans, "context.compact")
    assert {k: v for k, v in ok.attributes.items() if k.startswith("synapse.context.")} == {
        "synapse.context.reason": "context_budget", "synapse.context.before_tokens": 4321, "synapse.context.dropped_lines": 12}
    assert not [k for k in bad.attributes if k.startswith("synapse.context.")]

def test_filler_span_names_the_line_id_not_the_words(spans):
    deps = SimpleNamespace(filler_fired=0, call_id=CALL)
    said = lines.filler_source(deps, True, 0.6)(0)
    (s,) = named(spans, "filler")
    assert s.attributes["synapse.filler.line"] == f"first.{lines.filler_offset(CALL)}" and s.attributes["synapse.filler.delay_s"] == 0.6
    assert said and said not in repr(dict(s.attributes))
    lines.filler_source(deps, False, 0.6)(1)
    assert named(spans, "filler")[1].attributes["synapse.filler.line"] == "step.1"
    assert not re.search(r"\s", repr([s.attributes["synapse.filler.line"] for s in named(spans, "filler")]).replace(", ", ","))


CARD, PIN = "4111111111111234", "4821"
DIGITS = [CARD, "4111 1111 1111 1234", "4111-1111-1111-1234", PIN, "48 21", "123456"]


@pytest.mark.parametrize("value", DIGITS)
def test_digits_only_value_never_exports_on_a_listed_or_unlisted_key(spans, value):
    keys = ["synapse.esc.id", "synapse.esc.state", "synapse.esc.reason", "synapse.handoff.to", "synapse.filler.line",
            "synapse.esc.note", "synapse.other"]
    emit_span("x", {k: value for k in keys})
    assert not named(spans, "x")[0].attributes.keys() & set(keys)
    with trace.get_tracer("x").start_as_current_span("raw") as sp:
        sp.set_attributes({k: value for k in keys})
    a = named(spans, "raw")[0].attributes
    assert all(value not in a[k] and PIN not in a[k] for k in keys)


def test_legit_values_still_export_and_digits_with_a_letter_pass(spans):
    ok = {"synapse.esc.id": "a1b2c3d4e5f6", "synapse.esc.state": "queued", "synapse.filler.line": "first.2",
          "synapse.handoff.to": "lost_card", "synapse.esc.reason": "escalation queued", "synapse.filler.step": 3}
    emit_span("y", ok)
    assert dict(named(spans, "y")[0].attributes) == ok
    with trace.get_tracer("x").start_as_current_span("raw") as sp:
        sp.set_attributes({**ok, "synapse.turn.role": "user"})
    assert dict(named(spans, "raw")[0].attributes) == {**ok, "synapse.turn.role": "user"}


from synapse.workers.common import TurnEvidence


def test_turn_cost_span_has_numeric_turn_and_call_cost(spans):
    e = TurnEvidence()
    m = dict(type="llm_metrics", ttft=0.5, cancelled=False, prompt_tokens=1000, prompt_cached_tokens=0,
             cache_creation_tokens=0, completion_tokens=100)
    e._metric(SimpleNamespace(**m))
    e._metric(SimpleNamespace(**m))
    a, b = (s.attributes for s in named(spans, "turn.cost"))
    assert a["synapse.cost.turn_usd"] > 0 and a["synapse.cost.turn_usd"] == pytest.approx(a["synapse.cost.call_usd"])
    assert b["synapse.cost.call_usd"] == pytest.approx(2 * b["synapse.cost.turn_usd"])


def test_unpriced_model_emits_no_cost_not_zero(spans):
    e = TurnEvidence()
    e.model = "no-such-model"
    e._metric(SimpleNamespace(type="llm_metrics", ttft=0.5, cancelled=False, prompt_tokens=10, prompt_cached_tokens=0,
                              cache_creation_tokens=0, completion_tokens=1))
    assert not named(spans, "turn.cost")


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), -1.0, True, "0.5", "4111111111111111"])
def test_cost_and_latency_values_must_be_finite_non_negative_numbers(spans, bad):
    keys = ["synapse.cost.turn_usd", "synapse.cost.call_usd", "synapse.tool.latency_s"]
    emit_span("c", {k: bad for k in keys})
    assert not named(spans, "c")[0].attributes.keys() & set(keys)
    with trace.get_tracer("x").start_as_current_span("raw") as sp:
        sp.set_attributes({k: bad for k in keys})
    assert all(named(spans, "raw")[0].attributes[k] == tracing.WITHHELD for k in keys)


def test_tool_keys_are_shaped_and_unlisted_tool_keys_are_masked(spans):
    emit_span("t", {"synapse.tool.name": "lookup_crm", "synapse.tool.outcome": "success", "synapse.tool.latency_s": 0.2,
                    "synapse.tool.args": "C1001"})
    assert dict(named(spans, "t")[0].attributes) == {"synapse.tool.name": "lookup_crm", "synapse.tool.outcome": "success",
                                                      "synapse.tool.latency_s": 0.2}
    emit_span("t2", {"synapse.tool.name": "4111111111111111", "synapse.tool.outcome": "my pin is 4821"})
    assert not named(spans, "t2")[0].attributes
    with trace.get_tracer("x").start_as_current_span("raw") as sp:
        sp.set_attributes({"synapse.tool.args": "C1001", "synapse.tool.result": "4111111111111111",
                           "synapse.tool.name": "4111111111111111", "synapse.cost.note": "4821"})
    a = named(spans, "raw")[0].attributes
    assert all(v == tracing.WITHHELD or "4111" not in v and "4821" not in v for v in a.values())
    assert a["synapse.tool.args"] != "C1001" and a["synapse.tool.name"] == tracing.WITHHELD


@pytest.mark.parametrize("outcome,reason", [("ok", "tool_ok"), ("success", "tool_ok"), ("refused", "tool_cap"), ("error", "tool_failed"),
                                            ("unavailable", "tool_breaker_open"), ("unavailable", "tool_gate_unavailable"),
                                            ("unknown", "outcome unknown")])
def test_every_runner_outcome_keeps_its_kind_reason_and_attempts(spans, outcome, reason):
    attrs = {"synapse.tool.name": "lookup_crm", "synapse.tool.outcome": outcome, "synapse.tool.kind": "connector",
             "synapse.tool.reason": reason, "synapse.tool.attempts": 2, "synapse.tool.latency_s": 0.1}
    emit_span("t", attrs)
    assert dict(named(spans, "t")[0].attributes) == attrs


def test_tool_reason_must_be_registered_and_kind_from_the_closed_set(spans):
    emit_span("t", {"synapse.tool.reason": "4111 1111 1111 1111", "synapse.tool.kind": "crm lookup", "synapse.tool.attempts": -1})
    assert not named(spans, "t")[0].attributes


def test_tool_span_keys_pass_the_otel_export_filter():
    from synapse.otel import _allowed
    assert all(_allowed(k, v) for k, v in {"synapse.tool.kind": "connector", "synapse.tool.reason": "tool_unavailable",
                                           "synapse.tool.attempts": 2, "synapse.tool.outcome": "unavailable"}.items())


def test_a_span_can_cover_a_given_start_and_end(spans):
    emit_span("handoff", {"synapse.handoff.to": "lost_card"}, CALL, start=100.0, end=107.5)
    (s,) = named(spans, "handoff")
    assert (s.end_time - s.start_time) / 1e9 == pytest.approx(7.5) and s.attributes["synapse.handoff.to"] == "lost_card"
