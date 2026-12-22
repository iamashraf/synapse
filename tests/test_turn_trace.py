"""The call's turn spans (workers/turn_trace.py) on harnessed calls: one `turn N: <class>` span per caller turn, its stages
as children at their real times, the hand-off as its own subtree, and the latency attributes scripts/perf/traces.py reads.
Spans go through the masking exporter, so what is asserted is what Langfuse would get."""
import statistics
import time
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from fake_llm import FakeLLM, Response, call, say
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from test_knowledge_agents import Q, SWIFT, kharness

import session_harness
from scripts.perf import traces
from session_harness import harness
from synapse import tracing
from synapse.tracing import CallSpanProcessor
from synapse.workers.common import LlmFailures, TurnEvidence, log_eot_predictions, log_turn_metrics
from synapse.workers.lines import CONTINUE
from synapse.workers import turn_trace
from synapse.workers.turn_trace import TurnTrace

ANSWER, CARDS, HELLO = "I can help with that card.", "You have one card.", "Hello there."
SLIP = "That's a card question. I'll pass you to our card team. Hold on."  # the first sentence is spoken, the announcement held
TTFT = 0.05
STAGES = {"eot_wait", "stt", "turn_hook", "guard", "llm", "tts", "playout", "output_check", "handoff", "knowledge"}


class Scripted(FakeLLM):
    """The same answer to a text on every request; a tool's output gets `after`."""

    def __init__(self, script: dict[str, Response], after: Response | None = None):
        super().__init__(ttft=TTFT)
        self.script, self.after = script, after

    def next_response(self, key):
        return self.script.get(key, self.after)


@pytest.fixture
def spans(livekit_tracer):
    from livekit.agents.telemetry import set_tracer_provider
    exp = InMemorySpanExporter()
    provider = TracerProvider()
    # as the worker's: the job's current agent and its prompt pin go on every span that names none of its own
    provider.add_span_processor(CallSpanProcessor(lambda: ("c1", "lost_card"), lambda agent: {"synapse.prompt.id": agent}))
    provider.add_span_processor(SimpleSpanProcessor(tracing.MaskingExporter(exp)))
    set_tracer_provider(provider, allow_pii=True)
    return exp


def wire(h) -> None:
    """agent.entrypoint's share of the turn trace: the session's metrics, each message, each hand-off."""
    failures = LlmFailures()
    h.evidence.attach(h.session)

    @h.session.on("conversation_item_added")
    def _(ev):
        item = ev.item
        answered = h.evidence.answers(item)
        failed, timed = (failures.take(), h.evidence.take(item)) if answered else (None, None)
        if item.type == "message":
            log_turn_metrics(item, h.call_id, h.session.current_agent.id, failed, timed, h.evidence.turns)
        if item.type == "agent_handoff" and item.old_agent_id:
            h.evidence.turns.handoff(item, item.old_agent_id, item.new_agent_id)


def predict(h, probability: float, threshold: float = 0.36) -> None:
    """The end-of-turn detector's verdict, through the worker's hook on livekit's activity."""
    from livekit.agents.voice.agent_activity import AgentActivity
    from livekit.agents.voice.events import EotPredictionEvent
    log_eot_predictions()
    fake = SimpleNamespace(_session=SimpleNamespace(userdata=h.deps, _session_host=None))
    AgentActivity.on_eot_prediction(fake, EotPredictionEvent(probability=probability, threshold=threshold, inference_duration=0.01, delay=0.2))


def tree(exp):
    out = exp.get_finished_spans()
    by_id = {s.context.span_id: s for s in out}
    turns = sorted((s for s in out if s.name.startswith("turn ")), key=lambda s: s.start_time)
    kids = lambda p: sorted((s for s in out if s.parent is not None and s.parent.span_id == p.context.span_id), key=lambda s: s.start_time)
    return turns, kids, by_id


def secs(s) -> float:
    return (s.end_time - s.start_time) / 1e9


def check_shape(turns, kids):
    """Every child sits inside its turn's time and is a known stage; nothing carries text or a withheld value."""
    for t in turns:
        for c in kids(t):
            assert c.name in STAGES or c.name.startswith(("tool ", "http ")), c.name
            assert t.start_time - 1e6 <= c.start_time and c.end_time <= t.end_time + 1e6, (t.name, c.name)
            for g in kids(c):
                assert c.start_time - 1e6 <= g.start_time and g.end_time <= c.end_time + 1e6, (c.name, g.name)
        for s in [t, *kids(t)]:
            assert tracing.WITHHELD not in repr(dict(s.attributes)), (s.name, dict(s.attributes))
            assert not any(w in repr(dict(s.attributes)) for w in ("lost my card", "card question", "4821", "SWIFT")), s.name


def as_observations(exp) -> list[dict]:
    """The spans as Langfuse's observations API returns them (scripts/perf/traces.py reads that shape)."""
    iso = lambda ns: datetime.fromtimestamp(ns / 1e9, timezone.utc).isoformat()
    return [{"id": f"{s.context.span_id:x}", "parentObservationId": f"{s.parent.span_id:x}" if s.parent else None, "name": s.name,
             "startTime": iso(s.start_time), "latency": secs(s), "type": "SPAN",
             "metadata": {"agent": s.attributes.get(tracing.AGENT_KEY), **{"attributes." + k: v for k, v in s.attributes.items()}}}
            for s in exp.get_finished_spans()]


def test_a_hand_off_a_tool_turn_and_a_ceiling_hit_turn_each_get_one_turn_span_with_their_stages(tmp_path, spans, monkeypatch):
    llm = Scripted({"I lost my card": Response("I lost my card", content=SLIP,
                                               tool_calls=call("I lost my card", "transfer", target="lost_card").tool_calls),
                    CONTINUE: say(CONTINUE, ANSWER), "my cards": call("my cards", "list_cards"), "hello": say("hello", HELLO)},
                   after=say("", CARDS))
    h = harness(tmp_path, verified=True, audio=0.4, llm=llm)
    wire(h)
    h.evidence.turns.pins = lambda agent: {"synapse.prompt.id": agent}
    counted = []
    monkeypatch.setattr(turn_trace, "_count_moment", lambda name, attrs, span: counted.append((name, attrs["synapse.handoff.to"])))
    h.run("I lost my card")
    h.run("my cards")
    predict(h, 0.2)  # below the threshold: the library waits its ceiling
    monkeypatch.setattr(session_harness, "END_OF_TURN_S", 2.5)
    h.run("hello")
    h.evidence.turns.close()
    turns, kids, _ = tree(spans)
    named = {t.attributes["synapse.turn.index"]: t for t in turns}
    assert [named[i].name for i in (1, 2, 3)] == ["turn 1: handoff", "turn 2: tool", "turn 3: no_tool"]
    check_shape(turns, kids)

    handoff_turn = named[1]
    stage = {c.name: c for c in kids(handoff_turn)}
    assert {"eot_wait", "turn_hook", "llm", "handoff", "playout"} <= set(stage), sorted(stage)
    assert "guard" in {g.name for g in kids(stage["turn_hook"])}  # the screen ran inside the hook
    ho = stage["handoff"]
    assert (ho.attributes["synapse.handoff.from"], ho.attributes["synapse.handoff.to"]) == ("front_door", "lost_card")
    assert counted == [("handoff", "lost_card")]  # synapse.moments{handoff} still counts each hand-off once
    inside = {g.name: g for g in kids(ho)}
    assert {"tool transfer", "http handoff", "playout"} <= set(inside), sorted(inside)  # it starts at the tool that asked for it
    assert inside["playout"].attributes.get("synapse.turn.line") is None  # the old agent's first sentence, while the tool waited
    events = [c.attributes["synapse.turn.output"] for c in kids(handoff_turn) if c.name == "output_check"]
    assert events == ["held", "dropped"]  # the announcement was held, then dropped at the transfer call
    dropped = next(c for c in kids(handoff_turn) if c.attributes.get("synapse.turn.output") == "dropped")
    assert dropped.attributes["synapse.tool.name"] == "transfer"
    a = handoff_turn.attributes
    assert a["synapse.turn.latency.eot"] == 0.42 and stage["eot_wait"].attributes["synapse.turn.eot.source"] == "silence"
    # an order of two events from the same turn start, not a cap on the clock: it holds on a loaded machine
    assert a["synapse.turn.latency.transfer_line_gap"] > 0
    assert a["synapse.turn.latency.transfer_line_gap"] < a["synapse.turn.latency.new_agent_gap"]
    assert a["synapse.turn.latency.llm1"] >= TTFT and "front_door>lost_card" in a["synapse.turn.summary"]
    # built after the turn, when the job runs lost_card: each stage keeps the pin of the agent it ran under
    models = [c for c in kids(handoff_turn) if c.name == "llm"]
    assert [m.attributes["synapse.prompt.id"] for m in models] == ["front_door", "lost_card"]
    assert handoff_turn.attributes["synapse.prompt.id"] == "front_door"
    # the same first token livekit put on its own llm_request span
    (first,) = [s for s in spans.get_finished_spans() if s.name == "llm_request" and s.start_time >= handoff_turn.start_time][:1]
    assert a["synapse.turn.latency.llm1"] == pytest.approx(first.attributes["gen_ai.response.time_to_first_chunk"], abs=1e-3)
    playouts = [c for c in kids(handoff_turn) if c.name == "playout"]
    assert [p.attributes.get("synapse.turn.line") for p in playouts] == ["transfer", None]  # then the fixed line, the new agent's answer

    tool_turn = named[2]
    (run,) = [c for c in kids(tool_turn) if c.name == "tool list_cards"]
    assert run.attributes["synapse.tool.name"] == "list_cards"
    assert tool_turn.attributes["synapse.turn.latency.tool"] == pytest.approx(secs(run), abs=0.002)
    assert [c.name for c in kids(tool_turn) if c.name == "llm"] == ["llm", "llm"] and "synapse.turn.latency.llm2" in tool_turn.attributes

    held = named[3]
    (eot,) = [c for c in kids(held) if c.name == "eot_wait"]
    assert eot.attributes["synapse.turn.eot.ceiling_hit"] is True and held.attributes["synapse.turn.eot.ceiling_hit"] is True
    assert eot.attributes["synapse.turn.eot.delay_s"] == 2.5 and secs(eot) == pytest.approx(2.5, abs=1e-3)
    assert (eot.attributes["synapse.turn.eot.probability"], eot.attributes["synapse.turn.eot.threshold"]) == (0.2, 0.36)
    assert "eot 2.50 ceiling" in held.attributes["synapse.turn.summary"]
    assert "synapse.turn.eot.ceiling_hit" not in named[2].attributes  # no prediction that turn: nothing claimed

    rows = traces.rows_from_obs(as_observations(spans))
    assert sorted(r["class"] for r in rows) == ["handoff", "no_tool", "opening", "tool"]  # the harness backdates turn 3 by its 2.5 s
    for t in (named[1], named[2], named[3]):
        r = min(rows, key=lambda r: abs(r["t0"] - t.start_time / 1e9))
        assert r["t0"] == pytest.approx(t.start_time / 1e9, abs=1e-5)
        assert r["class"] == t.attributes["synapse.turn.class"] and r["has_user"]
        for k in ("eot", "llm1", "llm2", "tool", "tts_ttfb", "handoff_span", "transfer_line_gap", "new_agent_gap"):
            assert r[k] == t.attributes.get(f"synapse.turn.latency.{k}"), (t.name, k)
        assert r["first_speak"] == pytest.approx(r["user_end"] + t.attributes["synapse.turn.latency.e2e_server"])


def test_a_filler_playout_is_marked_not_an_answer_so_the_waterfall_can_tell_it_from_the_answer(spans):
    """scripts/perf/waterfall.py reads synapse.turn.answer on playout spans: false for a waiting line, true for the first answer."""
    tt = TurnTrace("front_door")
    now = time.time()
    user = SimpleNamespace(id="u1", role="user", type="message", metrics={"stopped_speaking_at": now - 0.2, "end_of_turn_delay": 0.2}, interrupted=False)
    agent = lambda at: SimpleNamespace(id=f"a{at}", role="assistant", type="message", metrics={"started_speaking_at": now + at, "stopped_speaking_at": now + at + 0.5},
                                       interrupted=False, created_at=now + at)
    tt.message(user, "front_door", {"role": "user"}, None)
    tt.message(agent(1.0), "front_door", {"role": "assistant"}, None)  # the filler: no evidence taken
    tt.message(agent(3.0), "front_door", {"role": "assistant"}, {})  # the answer
    tt.close(final=True)
    turns, kids, _ = tree(spans)
    flags = [(p.attributes["synapse.turn.answer"], p.start_time) for t in turns for p in kids(t) if p.name == "playout"]
    assert [f[0] for f in flags] == [False, True] and flags[0][1] < flags[1][1]


def test_a_knowledge_turn_is_classed_by_its_search(tmp_path, spans):
    h = kharness(tmp_path, knowledge={Q: SWIFT}, llm=Scripted({Q: say(Q, "A SWIFT payment costs £15 [1].")}), audio=0.4)
    wire(h)
    h.run(Q)
    h.evidence.turns.close()
    turns, kids, _ = tree(spans)
    (t,) = [t for t in turns if t.attributes["synapse.turn.index"] == 1]
    assert t.name == "turn 1: knowledge"
    (k,) = [c for c in kids(t) if c.name == "knowledge"]
    assert k.attributes["synapse.knowledge.status"] == "cited"
    check_shape(turns, kids)


def test_the_turn_spans_hang_on_the_session_root_and_a_typed_turn_opens_its_own(livekit_tracer):
    from livekit.agents.telemetry import set_tracer_provider, tracer
    from opentelemetry import trace
    exp = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exp))
    set_tracer_provider(provider)
    root = tracer.start_span("agent_session")
    turns = TurnTrace("front_door", root=lambda: trace.set_span_in_context(root))
    now = time.time()
    item = lambda role, **kw: SimpleNamespace(id=role, type="message", role=role, metrics={}, created_at=now, **kw)  # noqa: E731
    turns.message(item("user"), "front_door", {}, None)  # a typed line: no hook ran
    turns.message(item("assistant", interrupted=False), "front_door", {}, {"model_requests": 1, "model_ttft": [0.3]})
    turns.close()
    root.end()
    (t,) = [s for s in exp.get_finished_spans() if s.name.startswith("turn ")]
    assert t.name == "turn 1: no_tool" and t.parent.span_id == root.context.span_id
    assert t.attributes["synapse.turn.latency.llm1"] == 0.3


@pytest.mark.timing
def test_building_a_turn_costs_microseconds_a_span(livekit_tracer):
    """The build runs on the loop one pass after the close (the next caller line). With the worker's processors (call
    stamps, batch export; the masking runs on the export thread) one turn of 16 stages costs well under a millisecond."""
    from livekit.agents.telemetry import set_tracer_provider
    from opentelemetry.sdk.trace.export import BatchSpanProcessor
    provider = TracerProvider()
    pins = {"synapse.prompt.id": "front_door", "synapse.prompt.version": "v001", "synapse.prompt.sha": "0" * 64}
    provider.add_span_processor(CallSpanProcessor(lambda: ("c1", "front_door"), lambda agent: pins))
    provider.add_span_processor(BatchSpanProcessor(tracing.MaskingExporter(InMemorySpanExporter())))
    set_tracer_provider(provider, allow_pii=True)
    turns, took = TurnTrace("front_door"), []
    for n in range(30):
        now = time.time()
        turns.caller(SimpleNamespace(id=f"m{n}", metrics={"end_of_turn_delay": 0.4, "stopped_speaking_at": now - 1}))
        for i in range(15):
            turns.stage("llm" if i % 3 else "http record", now - 0.9 + i * 0.05, now - 0.88 + i * 0.05, {"synapse.turn.total_s": 0.02})
        t = time.perf_counter()
        turns.close()
        took.append(time.perf_counter() - t)
    provider.shutdown()
    median = statistics.median(took)
    assert median < 0.002, f"{median * 1000:.2f} ms to build one turn"
    print(f"turn build on the loop: {median * 1e6:.0f} us median for 1 turn span + 16 children")


def _line(role: str, start: float, end: float, n: int):
    return SimpleNamespace(type="message", role=role, id=f"{role}{n}", interrupted=False, created_at=start,
                           metrics={"started_speaking_at": start, "stopped_speaking_at": end} if role == "assistant" else {"stopped_speaking_at": end})


def test_the_longest_silence_after_a_filler_is_a_turn_latency_and_a_stage_metric(spans):
    """Caller stops at 100; filler 100.6 to 102.4; a second filler 105.8 to 107.6; the answer starts at 109.0. The longest
    silence after a filler is 3.4 s, between the two fillers."""
    tt = TurnTrace("products_loans")
    tt.message(_line("user", 99.0, 100.0, 1), "products_loans", {}, None)
    tt.message(_line("assistant", 100.6, 102.4, 2), "products_loans", {}, None)   # a filler: no taken evidence
    tt.message(_line("assistant", 105.8, 107.6, 3), "products_loans", {}, None)
    tt.message(_line("assistant", 109.0, 111.0, 4), "products_loans", {}, {})      # the answer
    tt.message(_line("user", 112.0, 113.0, 5), "products_loans", {}, None)         # the next caller line closes the turn
    tt.close(final=True)
    by_index = {s.attributes.get("synapse.turn.index"): s for s in spans.get_finished_spans() if s.name.startswith("turn ")}
    assert by_index[1].attributes["synapse.turn.latency.filler_silence"] == pytest.approx(3.4)
    assert "synapse.turn.latency.filler_silence" not in by_index[2].attributes   # no filler, no value
    from synapse import otel
    assert otel.DOMAIN_KEYS["synapse.turn.stage"].fullmatch("filler_silence")
