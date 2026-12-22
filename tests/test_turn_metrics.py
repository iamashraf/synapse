"""The turn metrics Grafana reads (synapse.turns, synapse.turn.stage, synapse.call.longest_dead_air) from a harnessed call,
and call-state's concurrency gauges and lock wait: values on the harness's clock, labels on the allow-list only."""
import threading
import time

import pytest
from fake_llm import Response, call, say

import session_harness
from session_harness import harness
from synapse import otel
from synapse.callstate import store as store_mod
from synapse.workers.lines import CONTINUE
from synapse.workers.turn_trace import TurnTrace
from tests.test_otel_metrics import points, t  # noqa: F401 (fixture)
from tests.test_turn_trace import ANSWER, CARDS, HELLO, SLIP, Scripted, predict, spans, wire  # noqa: F401 (fixture)

ALLOWED = otel.METRIC_KEYS | set(otel.DOMAIN_KEYS)
PERSONAL = ("lost my card", "my cards", "hello", "c1", "4821")


def stage_points(tel):
    return [(dict(p.attributes), p) for p in points(tel, "synapse.turn.stage")]


def one(tel, **labels):
    """The one series of synapse.turn.stage whose labels are exactly these (dots for underscores)."""
    want = {k.replace("__", "."): v for k, v in labels.items()}
    [p] = [p for a, p in stage_points(tel) if a == want]
    return p


def test_a_harnessed_call_records_each_stage_by_agent_class_and_eot_and_no_personal_label(tmp_path, spans, monkeypatch, t):
    llm = Scripted({"I lost my card": Response("I lost my card", content=SLIP,
                                               tool_calls=call("I lost my card", "transfer", target="lost_card").tool_calls),
                    CONTINUE: say(CONTINUE, ANSWER), "my cards": call("my cards", "list_cards"), "hello": say("hello", HELLO)},
                   after=say("", CARDS))
    h = harness(tmp_path, verified=True, audio=0.4, llm=llm)
    wire(h)
    h.run("I lost my card")
    h.run("my cards")
    predict(h, 0.2)  # below the threshold: the library waits its ceiling
    monkeypatch.setattr(session_harness, "END_OF_TURN_S", 2.5)
    h.run("hello")
    h.evidence.turns.close(final=True)

    turns = {tuple(sorted(p.attributes.items())): p.value for p in points(t, "synapse.turns")}
    assert turns == {(("gen_ai.agent.name", "front_door"), ("synapse.turn.class", "handoff"), ("synapse.turn.eot", "silence")): 1,
                     (("gen_ai.agent.name", "lost_card"), ("synapse.turn.class", "tool"), ("synapse.turn.eot", "silence")): 1,
                     (("gen_ai.agent.name", "lost_card"), ("synapse.turn.class", "no_tool"), ("synapse.turn.eot", "held")): 1}

    # end of turn: the harness's 0.42 s silence twice, then the 2.5 s ceiling the detector's low score held the turn to
    silence = one(t, gen_ai__agent__name="lost_card", synapse__turn__stage="eot", synapse__turn__eot="silence")
    assert silence.count == 1 and silence.sum == pytest.approx(0.42)
    held = one(t, gen_ai__agent__name="lost_card", synapse__turn__stage="eot", synapse__turn__eot="held")
    assert held.count == 1 and held.sum == pytest.approx(2.5)
    assert held.bucket_counts[otel.TURN_BUCKETS.index(2.5)] == 1  # on the 2.5 edge: the le="2.5" bucket counts it
    assert one(t, gen_ai__agent__name="front_door", synapse__turn__stage="eot", synapse__turn__eot="silence").sum == pytest.approx(0.42)

    # dead air: one e2e per answered turn, the held turn's over 2.5 s; the call's longest is that one, counted once
    e2e = {(a["synapse.turn.class"], a["synapse.turn.eot"]): p for a, p in stage_points(t) if a["synapse.turn.stage"] == "e2e"}
    assert set(e2e) == {("handoff", "silence"), ("tool", "silence"), ("no_tool", "held")}
    assert all(p.count == 1 for p in e2e.values())
    assert e2e[("no_tool", "held")].sum > 2.5 > max(e2e[("handoff", "silence")].sum, e2e[("tool", "silence")].sum)
    [longest] = points(t, "synapse.call.longest_dead_air")
    assert longest.count == 1 and longest.sum == pytest.approx(max(p.sum for p in e2e.values()))
    assert not dict(longest.attributes)

    # the hand-off by agent pair: switch (tool start to agent switch), call-state's hop, the line, the new agent's answer
    pair = {"synapse.handoff.from": "front_door", "synapse.handoff.to": "lost_card"}
    got = {a["synapse.turn.stage"]: p.sum for a, p in stage_points(t) if a.keys() - {"synapse.turn.stage"} == pair.keys()}
    assert set(got) == {"handoff_span", "handoff_switch", "handoff_callstate", "transfer_line_gap", "new_agent_gap"}
    assert all(dict(a) == {"synapse.turn.stage": s, **pair} for a, p in stage_points(t) if (s := a["synapse.turn.stage"]) in got)
    assert 0 < got["handoff_callstate"] <= got["handoff_switch"] and 0 < got["transfer_line_gap"] < got["new_agent_gap"]
    tool_turn = one(t, gen_ai__agent__name="lost_card", synapse__turn__stage="tool")
    assert tool_turn.count == 1 and tool_turn.sum > 0
    assert one(t, gen_ai__agent__name="lost_card", synapse__turn__stage="llm2").count == 1

    for a, _ in stage_points(t) + [(dict(p.attributes), p) for p in points(t, "synapse.turns")]:
        assert set(a) <= ALLOWED, a
        assert all(otel.DOMAIN_KEYS[k].fullmatch(v) for k, v in a.items() if k in otel.DOMAIN_KEYS), a
        assert not any(w in repr(a) for w in PERSONAL), a


def test_turn_zero_and_a_typed_line_count_no_end_of_turn_wait(t):
    turns = TurnTrace("front_door")
    turns.stage("playout", 0.0, 1.0)  # the greeting: turn 0 answers no caller line
    turns.message(type("I", (), {"id": "u", "role": "user", "metrics": {"stopped_speaking_at": 10.0}, "created_at": 10.0})(), "front_door", {}, None)
    turns.message(type("I", (), {"id": "a", "role": "assistant", "metrics": {"started_speaking_at": 11.0}, "created_at": 11.0,
                                 "interrupted": False})(), "front_door", {}, {"model_ttft": [0.3]})
    turns.close(final=True)
    [p] = points(t, "synapse.turns")
    assert dict(p.attributes) == {"gen_ai.agent.name": "front_door", "synapse.turn.class": "no_tool"}  # typed: no eot label
    assert {a["synapse.turn.stage"]: p.sum for a, p in stage_points(t)} == {"e2e": 1.0, "llm1": 0.3}
    assert dict(one(t, gen_ai__agent__name="front_door", synapse__turn__stage="e2e", synapse__turn__class="no_tool").attributes)


def test_the_concurrency_gauges_read_the_limiter_and_wait_for_setup(t, monkeypatch):
    from synapse.callstate.limits import InMemoryCallLimiter
    lim = InMemoryCallLimiter(100, 60.0, 7, 600.0, 100, 5)
    monkeypatch.setattr(otel, "_gauges", {})
    monkeypatch.setattr(otel, "_current", None)
    otel.gauge("synapse.callstate.app", "synapse.calls.active", lim.live, unit="{call}")  # before setup: kept
    otel.gauge("synapse.callstate.app", "synapse.calls.capacity", lambda: lim.max_concurrent, unit="{call}")
    monkeypatch.setattr(otel, "_current", t)
    for name in list(otel._gauges):  # as setup() does
        otel._make_gauge(t, name)
    assert lim.admit("a", 1.0, "c1") is None and lim.admit("b", 1.0, "c2") is None
    [active], [cap] = points(t, "synapse.calls.active"), points(t, "synapse.calls.capacity")
    assert (active.value, cap.value) == (2, 7) and not dict(active.attributes)
    otel.gauge("synapse.callstate.app", "synapse.calls.active", lambda: 1 / 0, unit="{call}")  # a failing read reports none
    assert points(t, "synapse.calls.active") == []


def test_the_app_lock_counts_only_a_wait(t):
    lock = store_mod.WaitTimedRLock()
    with lock:
        with lock:  # re-entrant: no wait
            assert lock._is_owned()
    assert points(t, "synapse.callstate.lock_wait") == []
    held, go = threading.Event(), threading.Event()

    def holder():
        with lock:
            held.set()
            go.wait(2)
            time.sleep(0.03)

    th = threading.Thread(target=holder)
    th.start()
    held.wait(2)
    assert lock.acquire(blocking=False) is False
    go.set()
    with lock:
        pass
    th.join()
    [p] = points(t, "synapse.callstate.lock_wait")
    assert p.count == 1 and p.sum >= 0.02 and dict(p.attributes) == {"synapse.lock.site": "background", "synapse.lock.outcome": "got"}
    assert store_mod.Store.lock_factory is store_mod.WaitTimedRLock


@pytest.mark.timing
def test_the_turn_metrics_cost_microseconds_a_turn(t):
    """synapse.turn.stage and synapse.turns at a turn's close: telemetry on against off, over a 12-value hand-off turn."""
    def build():
        turns = TurnTrace("front_door")
        took = []
        for n in range(200):
            turns.caller(type("M", (), {"id": f"m{n}", "metrics": {"end_of_turn_delay": 0.4, "transcription_delay": 0.2,
                                                                   "on_user_turn_completed_delay": 0.1, "stopped_speaking_at": 100.0}})())
            tt = turns.turn
            tt.answer = ({"e2e_latency": 1.2, "tts_node_ttfb": 0.2}, {"model_ttft": [0.3, 0.4], "tool_runs": [{"s": 0.2}]})
            tt.handoff = {"at": 101.0, "start": 100.5, "from": "front_door", "to": "lost_card", "first": 101.5, "line": 101.2, "answer": 101.8}
            tt.stages.append(("http handoff", 100.6, 100.7, {}, "front_door"))
            started = time.perf_counter()
            turns._metrics(tt, "handoff", turns._latency(tt, 0.4, 0.2, 0.1), tt.stages)
            took.append(time.perf_counter() - started)
        return sorted(took)[len(took) // 2]

    on = build()
    otel._current = None
    off = build()
    cost = on - off
    print(f"turn metrics: {cost * 1e6:.0f} us a turn (on {on * 1e6:.0f}, off {off * 1e6:.0f})")
    assert cost < 0.0005
