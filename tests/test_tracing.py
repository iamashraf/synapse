import base64
import json
import re
import socket
import subprocess
import sys
import threading
import time

import pytest
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import SpanKind, Status, StatusCode

from synapse.tracing import (CallSpanProcessor, MaskingExporter, call_attributes, exporter_headers, flush,
                             inject_headers, make_provider)

KEYS = {"LANGFUSE_HOST": "http://lf:3000", "LANGFUSE_PUBLIC_KEY": "pk-lf-x", "LANGFUSE_SECRET_KEY": "sk-lf-y"}


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_off_without_endpoint():
    assert make_provider("svc", env={}) is None
    assert make_provider("svc", env={"LANGFUSE_HOST": ""}) is None


def test_endpoint_without_keys_stops_startup():
    for drop in ("LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY"):
        with pytest.raises(ValueError):
            make_provider("svc", env={k: v for k, v in KEYS.items() if k != drop})


def test_secret_key_from_file_and_plain_refused_under_strict(tmp_path):
    p = tmp_path / "sk"
    p.write_text("sk-lf-y\n")
    p.chmod(0o600)
    env = {"LANGFUSE_HOST": "http://lf:3000", "LANGFUSE_PUBLIC_KEY": "pk-lf-x", "LANGFUSE_SECRET_KEY_FILE": str(p),
           "SYNAPSE_REQUIRE_SECRET_FILES": "1"}
    assert make_provider("svc", env=env) is not None
    with pytest.raises(ValueError, match="LANGFUSE_SECRET_KEY"):
        make_provider("svc", env={**KEYS, "SYNAPSE_REQUIRE_SECRET_FILES": "1"})
    with pytest.raises(ValueError, match="both"):
        make_provider("svc", env={**env, "LANGFUSE_SECRET_KEY": "sk-lf-y"})


def test_exporter_headers_for_v4():
    h = exporter_headers("pk-lf-x", "sk-lf-y")
    assert h["x-langfuse-ingestion-version"] == "4"
    assert base64.b64decode(h["Authorization"].removeprefix("Basic ")) == b"pk-lf-x:sk-lf-y"


def test_call_attributes():
    assert call_attributes("c1", "lost_card") == {"langfuse.session.id": "c1", "gen_ai.conversation.id": "c1",
                                                   "langfuse.observation.metadata.agent": "lost_card"}


def test_processor_stamps_call_and_overrides_room_sid(mem):
    provider, exp = mem
    provider.add_span_processor(CallSpanProcessor(lambda: ("c1", "front_door")))
    provider.get_tracer("t").start_span("s", attributes={"gen_ai.conversation.id": "RM_abc"}).end()
    a = exp.get_finished_spans()[0].attributes
    assert a["langfuse.session.id"] == "c1" and a["gen_ai.conversation.id"] == "c1"
    assert a["langfuse.observation.metadata.agent"] == "front_door"


def test_processor_stamps_every_span_not_only_the_root(mem):
    provider, exp = mem
    provider.add_span_processor(CallSpanProcessor(lambda: ("c1", "lost_card")))
    t = provider.get_tracer("t")
    with t.start_as_current_span("root"):
        with t.start_as_current_span("child"):
            t.start_span("grandchild").end()
    assert len(exp.get_finished_spans()) == 3
    assert all(s.attributes["langfuse.session.id"] == "c1" and s.attributes["langfuse.observation.metadata.agent"] == "lost_card"
               for s in exp.get_finished_spans())


def test_processor_keeps_agent_named_at_start(mem):
    provider, exp = mem
    provider.add_span_processor(CallSpanProcessor(lambda: ("c1", "lost_card")))
    provider.get_tracer("t").start_span("s", attributes={"langfuse.observation.metadata.agent": "summariser"}).end()
    assert exp.get_finished_spans()[0].attributes["langfuse.observation.metadata.agent"] == "summariser"


def test_processor_outside_a_job_leaves_span_alone(mem):
    provider, exp = mem

    def boom():
        raise RuntimeError("no job")
    provider.add_span_processor(CallSpanProcessor(lambda: None))
    provider.add_span_processor(CallSpanProcessor(boom))
    provider.get_tracer("t").start_span("s").end()
    assert "langfuse.session.id" not in exp.get_finished_spans()[0].attributes


def test_masking_exporter_masks_spoken_pin_and_account_numbers():
    inner = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(MaskingExporter(inner)))
    s = provider.get_tracer("t").start_span("s", attributes={"gen_ai.input.messages": '[{"content":"my pin is 4821"}]'})
    s.add_event("e", {"lk.pii.text": "account 12345678901"})
    s.end()
    out = inner.get_finished_spans()[0]
    assert "4821" not in out.attributes["gen_ai.input.messages"] and "my pin is" in out.attributes["gen_ai.input.messages"]
    assert "12345678901" not in out.events[0].attributes["lk.pii.text"]


def test_masking_exporter_masks_exception_text():
    inner = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(MaskingExporter(inner)))
    provider.get_tracer("t").start_span("s", attributes={"exception.message": "bad pin 4821"}).end()
    assert "4821" not in inner.get_finished_spans()[0].attributes["exception.message"]


def test_masking_exporter_masks_spoken_digits_in_exception_text():
    inner = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(MaskingExporter(inner)))
    said = "four zero one one eight eight two three"
    span = provider.get_tracer("t").start_span("s", attributes={"exception.message": said})
    span.end()
    assert "four zero one one" not in inner.get_finished_spans()[0].attributes["exception.message"]


def test_masking_exporter_leaves_timing_and_ids_untouched():
    inner = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(MaskingExporter(inner)))
    keep = {"langfuse.observation.completion_start_time": '"2026-11-13T10:48:21.123456Z"',
            "lk.llm_metrics": '{"timestamp": 1794567890.123, "request_id": "msg_0123456789012345"}'}
    provider.get_tracer("t").start_span("s", attributes=keep, kind=SpanKind.CLIENT).end()
    out = inner.get_finished_spans()[0]
    assert {k: out.attributes[k] for k in keep} == keep and out.kind == SpanKind.CLIENT


def _exported(name, attrs, error=False):
    inner = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(MaskingExporter(inner)))
    span = provider.get_tracer("t").start_span(name, attributes=attrs)
    if error:
        span.set_status(Status(StatusCode.ERROR, "boom"))
    span.end()
    return inner.get_finished_spans()[0].attributes


@pytest.mark.parametrize("name, attrs", [
    ("child", {}),
    ("callstate POST /calls", {"http.request.method": "POST", "http.route": "/calls", "http.response.status_code": 201,
                               "synapse.outcome": "allowed", "langfuse.session.id": "a" * 32}),
    ("observer.sentiment", {"gen_ai.request.model": "m", "gen_ai.usage.input_tokens": 9, "synapse.observer.value": "calm"}),
    ("tts_request", {"lk.pii.input_text": "your balance is ready"}),
    ("agent_turn", {"lk.pii.response.text": "hello", "lk.pii.user_input": ""}),
    ("list_cards", {"lk.pii.function_tool.arguments": "{}", "gen_ai.tool.name": "list_cards", "lk.pii.function_tool.output": "[]"}),
])
def test_every_exported_span_has_a_langfuse_input_and_output(name, attrs):
    """Langfuse shows "undefined" for a span with neither: every span leaves with both set, non-empty."""
    out = _exported(name, attrs)
    for side in ("langfuse.observation.input", "langfuse.observation.output"):
        assert out[side] not in ("", "{}", "[]"), side


def test_span_io_splits_what_ran_from_what_came_back():
    out = _exported("callstate POST /calls", {"http.request.method": "POST", "http.route": "/calls", "http.response.status_code": 201,
                                              "synapse.outcome": "allowed", "langfuse.session.id": "a" * 32,
                                              "langfuse.observation.metadata.agent": "front_door"}, error=True)
    assert json.loads(out["langfuse.observation.input"]) == {"agent": "front_door", "http.request.method": "POST", "http.route": "/calls"}
    assert json.loads(out["langfuse.observation.output"]) == {"http.response.status_code": 201, "synapse.outcome": "allowed", "status": "error"}
    assert json.loads(_exported("child", {})["langfuse.observation.input"]) == {"span": "child"}


def test_span_io_keeps_the_masked_content_side_and_never_shows_a_masked_key_in_the_summary():
    """One side carried as content stays (masked, as Langfuse would show it); the other is the summary. A content key never
    joins the summary, even masked."""
    out = _exported("tts_request", {"lk.pii.input_text": "my pin is 4821", "lk.pii.participant_identity": "caller-07711",
                                    "gen_ai.request.model": "kokoro", "lk.tts_metrics": '{"ttfb": 0.2}'})
    assert out["langfuse.observation.input"] == out["lk.pii.input_text"] and "4821" not in out["langfuse.observation.input"]
    assert "my pin is" in out["langfuse.observation.input"]
    summary = json.loads(out["langfuse.observation.output"])
    assert summary == {"gen_ai.request.model": "kokoro", "lk.tts_metrics": '{"ttfb": 0.2}', "status": "ok"}


def test_span_io_joins_an_agent_turn_as_langfuse_does_and_withholds_a_bad_observer_value():
    out = _exported("agent_turn", {"lk.pii.instructions": "be kind", "lk.pii.user_input": "hi"})
    assert json.loads(out["langfuse.observation.input"]) == [{"role": "system", "content": "be kind"}, {"role": "user", "content": "hi"}]
    out = _exported("observer.sentiment", {"synapse.observer.value": "the caller said 4821", "synapse.observer.error": "Timeout"})
    assert json.loads(out["langfuse.observation.output"]) == {"synapse.observer.error": "Timeout", "status": "ok"}


def test_span_io_shows_counts_under_any_key_but_never_a_masked_number():
    """A number _mask let through is exported as it is, so its count or timing shows; a long one it masked (now a string) does not."""
    out = json.loads(_exported("knowledge_answer", {"synapse.knowledge.tokens_input": 812, "synapse.knowledge.total_ms": 940,
                                                    "synapse.knowledge.status": "cited",
                                                    "synapse.knowledge.documents": "fees.md", "synapse.ops": 48213371})["langfuse.observation.output"])
    assert out == {"synapse.knowledge.tokens_input": 812, "synapse.knowledge.total_ms": 940, "synapse.knowledge.status": "cited",
                   "status": "ok"}


def test_span_io_leaves_a_span_with_both_content_sides_to_langfuse():
    out = _exported("llm_request", {"gen_ai.input.messages": '[{"content":"hi"}]', "gen_ai.output.messages": '[{"content":"yo"}]'})
    assert "langfuse.observation.input" not in out and "langfuse.observation.output" not in out


_DOWN_CHILD = "from synapse.tracing import make_provider\np = make_provider('svc', env={{**{keys!r}, 'LANGFUSE_HOST': 'http://127.0.0.1:{port}'}})\n" \
              "[p.get_tracer('t').start_span('s').end() for _ in range(3000)]\n"


def _run_down_child():
    code = _DOWN_CHILD.format(keys=KEYS, port=free_port())
    t0 = time.monotonic()
    subprocess.run([sys.executable, "-c", code], check=True, timeout=30)
    return time.monotonic() - t0


def test_exit_is_bounded_by_configuration_when_langfuse_is_down():
    # what bounds process exit: no exit hook drains the queue, and one export attempt cannot outlast its timeout
    provider = make_provider("svc", env={**KEYS, "LANGFUSE_HOST": f"http://127.0.0.1:{free_port()}"})
    assert provider._atexit_handler is None
    exporter = next(iter(provider._active_span_processor._span_processors)).span_exporter._inner
    assert exporter._client._timeout <= 5
    # a child that emits 3000 spans to a closed port must exit; the ceiling only catches a hang on the queue
    _run_down_child()


@pytest.mark.timing
def test_process_exits_promptly_when_langfuse_is_down():
    assert _run_down_child() < 3.0  # wall clock: measures the machine too, so it runs only with -m timing


def test_export_never_blocks_when_langfuse_is_down():
    # An export that never returns (Langfuse down, socket hung) must not stall the code that ends spans. No wall clock:
    # the emitting thread either finishes or hangs, and 30 s is only the hang ceiling.
    release = threading.Event()
    provider = make_provider("svc", env={**KEYS, "LANGFUSE_HOST": f"http://127.0.0.1:{free_port()}"})
    processor = next(iter(provider._active_span_processor._span_processors))
    processor.span_exporter._inner.export = lambda spans: release.wait(60)
    emit = threading.Thread(target=lambda: [provider.get_tracer("t").start_span("s").end() for _ in range(5000)], daemon=True)
    emit.start()  # more than the queue holds: the overflow is dropped, not waited on
    emit.join(30)
    hung = emit.is_alive()
    release.set()
    # else its exporter keeps retrying the closed port after the run ends. The exporter goes first: a shut-down exporter
    # fails each queued batch at once, where a plain provider.shutdown() retried them one by one for about 26 s.
    processor.span_exporter.shutdown()
    provider.shutdown()
    assert not hung


def test_inject_headers_carries_trace_context(mem):
    provider, _ = mem
    with provider.get_tracer("t").start_as_current_span("s"):
        assert "traceparent" in inject_headers({})


def test_livekit_exports_lk_pii_attributes_when_pii_allowed(livekit_tracer):
    # pins the SDK behaviour this piece relies on: lk.pii.* is NOT filtered under allow_pii=True
    from livekit.agents.telemetry import set_tracer_provider, tracer
    exp = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exp))
    set_tracer_provider(provider, allow_pii=True)
    with tracer.start_as_current_span("s", attributes={"lk.pii.x": "v"}):
        pass
    assert exp.get_finished_spans()[0].attributes["lk.pii.x"] == "v"


def test_memory_main_refuses_a_plain_credential_under_strict(monkeypatch):
    from synapse.memory.__main__ import main
    monkeypatch.setenv("SYNAPSE_REQUIRE_SECRET_FILES", "1")
    monkeypatch.setenv("LANGFUSE_SECRET_KEY", "sk-lf-y")
    with pytest.raises(ValueError, match="LANGFUSE_SECRET_KEY"):
        main()


def test_a_process_that_owns_no_call_root_never_starts_a_trace(monkeypatch, tmp_path):
    """Only call-state starts a call's trace. The worker, the observer and memory export a span only under a sampled
    parent (the call's root): livekit's job_entrypoint, a worker with no traceparent and an observer line with no stored
    root (carrier {}) export nothing, never a session-only trace. The worker's per-job setup and memory's app are run
    with make_provider recorded; the two main()s are checked by source, since running them starts a server or a worker."""
    import inspect
    from types import SimpleNamespace

    from opentelemetry.propagate import extract
    from opentelemetry.sdk.trace.sampling import ALWAYS_ON

    from synapse import tracing
    from synapse.control import __main__ as control_main
    from synapse.memory import app as memory_app
    from synapse.workers import agent, common
    assert make_provider("svc", env=KEYS).sampler is ALWAYS_ON  # call-state makes the roots
    assert make_provider("svc", env=KEYS, roots=False).sampler is tracing.UNDER_CALL
    made = []
    for mod in (common, memory_app):
        monkeypatch.setattr(mod, "make_provider", lambda service, **kw: made.append((service, kw)))
    monkeypatch.setattr(common.otel, "setup", lambda *a, **kw: None)
    common.setup_tracing(SimpleNamespace(userdata={}))
    memory_app.create_app(None, str(tmp_path / "m.db"))
    assert made == [("synapse-worker", {"roots": False}), ("memory", {"roots": False})]
    for fn, service in ((agent.main, "synapse-worker-main"), (control_main.main, "observer")):
        assert f'make_provider("{service}", roots=False)' in inspect.getsource(fn), service
    mem, provider = InMemorySpanExporter(), TracerProvider(sampler=tracing.UNDER_CALL)
    provider.add_span_processor(SimpleSpanProcessor(mem))
    t = provider.get_tracer("t")
    with t.start_as_current_span("job_entrypoint"):
        t.start_span("room_disconnect").end()
    t.start_span("observer.guard", context=extract({})).end()
    t.start_span("unsampled", context=extract({"traceparent": f"00-{'b' * 32}-{'c' * 16}-00"})).end()
    assert mem.get_finished_spans() == ()
    with t.start_as_current_span("observer.quality", context=extract({"traceparent": f"00-{'b' * 32}-{'c' * 16}-01"})):
        t.start_span("child").end()
    assert [s.name for s in mem.get_finished_spans()] == ["child", "observer.quality"]


@pytest.mark.parametrize("text", ["my pin is\n£1999", "my card number is\n£4821", "your pin\nit's £1999 pounds"])
def test_an_amount_on_the_line_after_a_secret_cue_is_withheld(text):
    from synapse.guard import mask_display
    from synapse.tracing import mask_text
    assert not re.search(r"1999|4821", mask_text(text))
    assert not re.search(r"1999|4821", mask_display(text))
