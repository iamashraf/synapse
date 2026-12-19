"""Builder chat turns in Langfuse, through the operators' collector: one assistant.turn trace per turn, the chat id as its
session, a generation span per model call with counts only, and no trace that does not start at a turn."""
import threading
import time

import httpx
import pytest
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor, SpanExporter, SpanExportResult
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from synapse import otel, tracing, usage
from synapse.studio.assistant import __main__ as assistant_main
from synapse.studio.assistant.http import Studio
from synapse.studio.assistant.worker import AssistantWorker
from tests.test_studio_assistant_worker import SONNET, Model, Queue, read, say
from tests.test_otel_metrics import exemplars, t  # noqa: F401 (fixture)
from tests.test_studio_assistant_worker import env  # noqa: F401 (fixture)

ENDPOINT = "http://otel-collector:4318"
TRACES = "http://otel-collector:4319/v1/traces"  # the collector's token-gated traces receiver
ADMIN_TEXT = "build me a card agent for Zebulon Quarrington"
PROMPT = "SYSTEM-PROMPT-SENTINEL"
REPLY_TEXT = "Here is the Quarrington plan."


class Sink(SpanExporter):
    """Stands in for the OTLP exporter: keeps what the provider's chain (masking included) would send."""
    made: list["Sink"] = []

    def __init__(self, **kw):
        self.kw, self.spans = kw, []
        Sink.made.append(self)

    def export(self, spans):
        self.spans += spans
        return SpanExportResult.SUCCESS

    def shutdown(self):
        pass


def fits_the_collector(spans):
    """Every string the collector forwards fits its shape there (deploy/otel/collector.yaml deletes one that does not)."""
    import re
    for s in spans:
        for k, p in tracing.COLLECTOR_SPAN_SHAPES.items():
            if k in s.attributes:
                assert re.fullmatch(p, s.attributes[k]), (s.name, k, s.attributes[k])


class Traced:
    def __init__(self, provider):
        self.provider = provider

    def spans(self):
        self.provider.force_flush()
        return [s for x in Sink.made for s in x.spans]


def traces_env(tmp_path, token="tok-1\n"):
    f = tmp_path / "otel_traces_token"
    f.write_text(token)
    f.chmod(0o600)
    return {"OTEL_EXPORTER_OTLP_TRACES_ENDPOINT": TRACES, "OTEL_TRACES_TOKEN_FILE": str(f)}


@pytest.fixture
def traced(monkeypatch, tmp_path):
    """The process's tracing as main sets it up, with every global it touches restored after the test."""
    Sink.made = []
    monkeypatch.setattr(tracing, "OTLPSpanExporter", Sink)
    monkeypatch.setattr(tracing, "_moments", None)
    monkeypatch.setattr(tracing, "_stored", None)
    monkeypatch.setattr(tracing, "_FREE_MODELS", frozenset())
    monkeypatch.setattr(usage, "_SINKS", [])
    monkeypatch.setattr(usage, "_store_sink", lambda e: None)
    provider = assistant_main.setup_tracing({"OTEL_EXPORTER_OTLP_ENDPOINT": ENDPOINT, **traces_env(tmp_path)})
    assert provider is not None
    return Traced(provider)


class Metered(Model):
    """A scripted model whose call emits a usage event as the SDK meter does, in the thread the call runs in."""

    def call(self, system, messages, tools, *, budget_tokens):
        reply = super().call(system, messages, tools, budget_tokens=budget_tokens)
        time.sleep(0.02)  # the call's length as the meter reports it
        usage.emit(usage.event_of(role="builder", entry="cloud", model=SONNET, kind="anthropic-login", input=120,
                                  cache_read=40, cache_write=8, output=30, seconds=0.02))
        return reply


def run(env, traced, model):
    q = Queue([env.ask(ADMIN_TEXT)])
    w = AssistantWorker(q, env.port, model, prompt=PROMPT, limits=env.limits, clock=env.clock,
                        tracer=traced.provider.get_tracer("synapse.studio.assistant"))
    assert w.run_once() is True
    return q


def test_a_turn_is_one_trace_with_the_chat_id_as_session(env, traced):
    run(env, traced, Model([read(), say(REPLY_TEXT)]))
    spans = traced.spans()
    [root] = [s for s in spans if s.parent is None]
    assert root.name == "assistant.turn"
    assert root.attributes["langfuse.session.id"] == env.session.id == root.attributes["gen_ai.conversation.id"]
    assert root.attributes["synapse.outcome"] == "said"
    assert {s.context.trace_id for s in spans} == {root.context.trace_id}
    fits_the_collector(spans)


def test_the_turn_and_its_generations_carry_the_release_and_environment_the_collector_keeps(env, traced, monkeypatch):
    monkeypatch.setenv("SYNAPSE_RELEASE", "f088814d1a2b")
    monkeypatch.setenv("SYNAPSE_TRACE_ENV", "demo")
    run(env, traced, Metered([read(), say(REPLY_TEXT)]))
    spans = traced.spans()
    assert {s.name for s in spans} == {"assistant.turn", "llm_request"}
    for s in spans:
        assert (s.attributes[tracing.RELEASE_KEY], s.attributes[tracing.ENVIRONMENT_KEY]) == ("f088814d1a2b", "demo"), s.name
        assert set(s.attributes) <= tracing.COLLECTOR_SPAN_KEYS
    fits_the_collector(spans)


def test_the_turn_metrics_name_the_turn_trace_as_their_exemplar(t, env, traced):
    run(env, traced, Metered([read(), say()]))
    [turn] = [s for s in traced.spans() if s.name == "assistant.turn"]
    data = t.reader.get_metrics_data()
    for name in ("synapse.assistant.turns", "synapse.assistant.counted_tokens", "synapse.assistant.tool_rounds"):
        [e] = exemplars(data, name)
        assert (e.trace_id, e.span_id) == (turn.context.trace_id, turn.context.span_id), name


def test_a_crashed_turn_still_ends_its_span_with_the_outcome_and_no_exception_text(env, traced, monkeypatch):
    run(env, traced, Model([RuntimeError("Zebulon's card number 4111")]))
    monkeypatch.setattr(AssistantWorker, "_counted", staticmethod(lambda n: (_ for _ in ()).throw(RuntimeError("Zebulon 4111"))))
    with pytest.raises(RuntimeError):  # an error past run_once's own handler still puts no exception text on the span
        run(env, traced, Model([RuntimeError("boom")]))
    crashed, escaped = traced.spans()
    assert crashed.attributes["synapse.outcome"] == "unavailable" and "synapse.outcome" not in escaped.attributes
    for s in (crashed, escaped):
        assert not s.events and "Zebulon" not in str(s.status.description), s.events


def test_the_generation_span_is_a_child_of_the_turn_and_has_no_text(env, traced):
    run(env, traced, Metered([read(), say(REPLY_TEXT)]))
    spans = traced.spans()
    [turn] = [s for s in spans if s.name == "assistant.turn"]
    gens = [s for s in spans if s.name == "llm_request"]
    assert len(gens) == 2  # the model call runs in _timed's worker thread: it still hangs on the turn
    for g in gens:
        assert g.parent.span_id == turn.context.span_id and g.context.trace_id == turn.context.trace_id
        assert dict(g.attributes) == {
            "langfuse.observation.type": "generation", "gen_ai.operation.name": "chat", "gen_ai.request.model": SONNET,
            "gen_ai.usage.input_tokens": 120, "gen_ai.usage.output_tokens": 30, "gen_ai.usage.cache_read.input_tokens": 40,
            "gen_ai.usage.cache_write.input_tokens": 8, "synapse.outcome": "ok"}
        assert g.end_time - g.start_time == 20_000_000 and not g.events
        assert turn.start_time <= g.start_time and g.end_time <= turn.end_time
        assert set(g.attributes) <= tracing.COLLECTOR_SPAN_KEYS
    assert set(turn.attributes) <= tracing.COLLECTOR_SPAN_KEYS
    fits_the_collector(spans)
    for s in spans:
        for v in s.attributes.values():
            assert not any(w in str(v) for w in ("Zebulon", "Quarrington", "SENTINEL")), (s.name, v)


def test_a_local_model_generation_shows_zero_cost(env, traced, monkeypatch):
    monkeypatch.setattr(tracing, "_FREE_MODELS", frozenset({SONNET}))
    run(env, traced, Metered([say()]))
    [g] = [s for s in traced.spans() if s.name == "llm_request"]
    assert g.attributes["langfuse.observation.cost_details"] == tracing.ZERO_COST
    fits_the_collector([g])


def _eval_call():
    usage.emit(usage.event_of(role="eval.judge", entry="cloud", model=SONNET, kind="anthropic-login", input=1, cache_read=0,
                              cache_write=0, output=1, seconds=0.1))


def test_a_usage_event_outside_a_turn_opens_no_span(traced):
    _eval_call()
    assert traced.spans() == []
    # the sink's own check, under a provider that would export any root
    out = InMemorySpanExporter()
    p = TracerProvider()
    p.add_span_processor(SimpleSpanProcessor(out))
    tracing.use_moments(p)
    _eval_call()
    assert out.get_finished_spans() == ()


def test_a_moment_or_any_span_outside_a_turn_exports_nothing(traced):
    """agent_eval's DefinedAgent and improve run in this process with no turn: a moment (emit_span) or any other span there
    would be a root of its own, a trace that points to no chat. Only assistant.turn may start one."""
    tracing.emit_span("tool.call", {"synapse.tool.name": "lookup", "synapse.tool.outcome": "ok"})
    traced.provider.get_tracer("x").start_span("invoke_agent eval").end()
    assert traced.spans() == []
    with traced.provider.get_tracer("x").start_as_current_span("assistant.turn"):
        tracing.emit_span("tool.call", {"synapse.tool.name": "lookup", "synapse.tool.outcome": "ok"})
    turn, moment = sorted(traced.spans(), key=lambda s: s.name)
    assert moment.parent.span_id == turn.context.span_id  # inside a turn a moment is the turn's


def test_the_assistant_sends_traceparent_to_the_studio(traced):
    seen = []
    client = httpx.Client(base_url="http://studio:8804", transport=httpx.MockTransport(
        lambda r: (seen.append(r.headers.get("traceparent")), httpx.Response(200, json={"job": None}))[1]))
    studio = Studio(client)
    studio.post("/jobs/claim", {"kind": "assistant"})
    with traced.provider.get_tracer("x").start_as_current_span("assistant.turn") as turn:
        studio.post("/jobs/claim", {"kind": "assistant"})
    assert seen[0] is None  # outside a turn there is no trace to name
    assert seen[1].split("-")[1] == format(turn.get_span_context().trace_id, "032x")


def test_the_assistant_exports_to_the_collector_and_never_holds_the_langfuse_key(monkeypatch, tmp_path):
    """The collector forwards the spans to Langfuse with the key it alone holds. The worker sends them to the token-gated
    traces receiver (4319) with the bearer token from its file, never to the metrics and logs hop (4318), which takes no spans.
    The Langfuse settings alone turn nothing on."""
    Sink.made = []
    monkeypatch.setattr(tracing, "OTLPSpanExporter", Sink)
    lf = {"LANGFUSE_HOST": "http://langfuse-web:3000", "LANGFUSE_PUBLIC_KEY": "pk-lf-x", "LANGFUSE_SECRET_KEY": "sk-lf-x"}
    assert tracing.collector_provider("studio-assistant", "assistant.turn", lf) is None
    assert tracing.collector_provider("studio-assistant", "assistant.turn", {**lf, "OTEL_EXPORTER_OTLP_ENDPOINT": ENDPOINT}) is None
    assert Sink.made == []
    assert tracing.collector_provider("studio-assistant", "assistant.turn", {**lf, "OTEL_EXPORTER_OTLP_ENDPOINT": ENDPOINT, **traces_env(tmp_path)})
    [s] = Sink.made
    assert s.kw == {"endpoint": TRACES, "headers": {"Authorization": "Bearer tok-1"}, "timeout": 5}  # the file's newline trimmed


@pytest.mark.parametrize("token", [None, "", "\n"])
def test_a_traces_endpoint_without_a_token_file_stops_the_setup(monkeypatch, tmp_path, token):
    """Fail closed: the receiver refuses a span with no token, so a missing or empty token file is a configuration error, not a quiet loss."""
    Sink.made = []
    monkeypatch.setattr(tracing, "OTLPSpanExporter", Sink)
    env = {"OTEL_EXPORTER_OTLP_TRACES_ENDPOINT": TRACES} if token is None else traces_env(tmp_path, token)
    with pytest.raises(ValueError):
        tracing.collector_provider("studio-assistant", "assistant.turn", env)
    assert Sink.made == []


class Provider:
    def get_tracer(self, name):
        return ("tracer", name)


def test_main_traces_through_the_collector_and_flushes_on_exit(monkeypatch):
    built, flushed, provider = [], [], Provider()
    monkeypatch.setattr(otel, "setup", lambda *a, **k: None)
    monkeypatch.setattr(assistant_main, "setup_tracing", lambda env: built.append(env) or provider)
    monkeypatch.setattr(tracing, "flush", lambda p: flushed.append(p))
    monkeypatch.setattr(assistant_main, "AssistantWorker", lambda *a, **k: built.append(k["tracer"]) or object())
    monkeypatch.setattr(assistant_main, "run", lambda *a, **k: None)
    monkeypatch.setattr(assistant_main, "run_evals", lambda *a, **k: [])
    env = {"STUDIO_URL": "http://studio:8804", "OTEL_EXPORTER_OTLP_ENDPOINT": ENDPOINT}
    assert assistant_main.main(env, stop=threading.Event()) == 0
    assert built == [env, ("tracer", "synapse.studio.assistant")] and flushed == [provider]


def test_main_without_the_collector_traces_nothing(monkeypatch):
    monkeypatch.setattr(usage, "_SINKS", [])
    monkeypatch.setattr(tracing, "_moments", None)
    assert assistant_main.setup_tracing({}) is None and usage._SINKS == [] and tracing._moments is None
    assert assistant_main.setup_tracing({"OTEL_EXPORTER_OTLP_ENDPOINT": ENDPOINT}) is None and usage._SINKS == []

