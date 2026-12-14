"""The Builder assistant's turn metrics: turns by status, counted tokens per turn, cap hits by cap name."""
import threading
from dataclasses import fields, replace

import pytest

from synapse import otel
from synapse.evals.client import MAX_TOKENS
from synapse.providers.errors import ModelUnavailable
from synapse.studio.assistant import __main__ as assistant_main
from synapse.studio.assistant.limits import AssistantLimits
from synapse.studio.assistant.worker import AssistantWorker
from tests.test_otel_metrics import exemplars, points, t  # noqa: F401 (fixture)
from tests.test_studio_assistant_worker import SONNET, Model, Queue, read, say
from tests.test_studio_assistant_worker import env  # noqa: F401 (fixture)


def run(env, model, limits=None):
    q = Queue([env.ask()])
    AssistantWorker(q, env.port, model, prompt="P", limits=limits or env.limits, clock=env.clock).run_once()
    return q


def series(t, name):
    return {tuple(sorted(p.attributes.items())): p for p in points(t, name)}


def test_a_said_turn_counts_once_with_its_counted_tokens(t, env):
    run(env, Model([read(), say()]))
    assert {k: p.value for k, p in series(t, "synapse.assistant.turns").items()} == {(("synapse.assistant.status", "said"),): 1}
    [p] = points(t, "synapse.assistant.counted_tokens")
    assert (p.count, p.sum) == (1, 200)
    assert points(t, "synapse.assistant.cap_hits") == []


@pytest.mark.parametrize("cap", ["session_turns", "session_tokens", "daily_tokens_per_admin", "turn_tool_calls", "wall_s"])
def test_each_cap_counts_by_name(t, env, cap):
    other = env.assistant.create_session("adm-0101", "admin")
    limits = env.limits
    if cap == "session_turns":
        env.assistant.add_usage(env.session.id, 0, turns=40)
    elif cap == "session_tokens":
        env.assistant.add_usage(env.session.id, 60_000, turns=0)
    elif cap == "daily_tokens_per_admin":
        env.assistant.add_usage(other.id, 200_000, turns=0)
    else:
        limits = replace(limits, **{cap: 0})
    run(env, Model([read()]), limits)
    assert {k: p.value for k, p in series(t, "synapse.assistant.cap_hits").items()} == {(("synapse.cap", cap),): 1}
    assert cap in {f.name for f in fields(AssistantLimits)}  # every cap label is the limit's own field name
    assert {k: p.value for k, p in series(t, "synapse.assistant.turns").items()} == {(("synapse.assistant.status", "limit"),): 1}


@pytest.mark.parametrize("session_left,daily_left,cap", [
    (MAX_TOKENS - 1, MAX_TOKENS + 5000, "session_tokens"), (MAX_TOKENS + 5000, MAX_TOKENS - 1, "daily_tokens_per_admin"),
    (MAX_TOKENS - 1, MAX_TOKENS - 1, "session_tokens")])  # the last row pins the tie
def test_the_edge_stop_names_the_total_that_binds(t, env, session_left, daily_left, cap):
    """Under both caps but a call no longer fits: the tighter remaining total is the cap that ended it."""
    other = env.assistant.create_session("adm-0101", "admin")
    env.assistant.add_usage(env.session.id, env.limits.session_tokens - session_left, turns=0)
    env.assistant.add_usage(other.id, env.limits.daily_tokens_per_admin - daily_left - (env.limits.session_tokens - session_left), turns=0)
    run(env, Model([read()]))
    assert set(series(t, "synapse.assistant.cap_hits")) == {(("synapse.cap", cap),)}


def test_a_crashed_turn_counts_as_unavailable(t, env):
    run(env, Model([RuntimeError("boom")]))
    assert {k: p.value for k, p in series(t, "synapse.assistant.turns").items()} == {(("synapse.assistant.status", "unavailable"),): 1}
    assert points(t, "synapse.assistant.counted_tokens") == [] and points(t, "synapse.assistant.cap_hits") == []


def test_a_crash_after_a_paid_call_still_counts_its_tokens(t, env):
    real, seen = env.port.call_tool, []

    def call_tool(sid, name, args):
        seen.append(name)
        if len(seen) == 2:  # the first is the turn's own catalogue read; the second is the tool round after the paid call
            raise RuntimeError("boom")
        return real(sid, name, args)

    env.port.call_tool = call_tool
    run(env, Model([read(150), say()]))
    assert set(series(t, "synapse.assistant.turns")) == {(("synapse.assistant.status", "unavailable"),)}
    [p] = points(t, "synapse.assistant.counted_tokens")
    assert (p.count, p.sum) == (1, 150) and env.assistant.session(env.session.id).tokens == 150


def test_a_turn_without_a_model_call_records_no_token_sample(t, env):
    env.assistant.add_usage(env.session.id, 0, turns=40)
    run(env, Model([read()]))
    assert set(series(t, "synapse.assistant.turns")) == {(("synapse.assistant.status", "limit"),)}
    assert points(t, "synapse.assistant.counted_tokens") == []


def rounds(t):
    return [(p.count, p.sum) for p in points(t, "synapse.assistant.tool_rounds")]


def test_a_turn_observes_its_tool_rounds_once(t, env):
    run(env, Model([read(), read(), say()]))
    assert rounds(t) == [(1, 2)]
    [p] = points(t, "synapse.assistant.tool_rounds")
    assert tuple(p.explicit_bounds) == (0, 1, 2, 3, 4, 6, 8, 12, 16) and p.attributes == {}


def test_a_turn_that_says_at_once_observes_zero_rounds(t, env):
    run(env, Model([say()]))
    assert rounds(t) == [(1, 0)]


def test_a_cap_ended_turn_observes_the_rounds_it_made(t, env):
    run(env, Model([read(), read()]), replace(env.limits, turn_tool_calls=1))
    assert rounds(t) == [(1, 1)]


@pytest.mark.parametrize("setup", ["turns", "ended"])
def test_a_refusal_before_any_turn_observes_nothing(t, env, setup):
    if setup == "turns":
        env.assistant.add_usage(env.session.id, 0, turns=40)
    else:
        env.assistant.set_status(env.session.id, "ended")
    run(env, Model([say()]))
    assert rounds(t) == []


def test_a_crashed_turn_observes_the_rounds_so_far(t, env):
    real, seen = env.port.call_tool, []

    def call_tool(sid, name, args):
        seen.append(name)
        if len(seen) == 4:  # the catalogue read, two completed rounds, then the third tool call raises
            raise RuntimeError("boom")
        return real(sid, name, args)

    env.port.call_tool = call_tool
    run(env, Model([read(), read(), read(), say()]))
    assert set(series(t, "synapse.assistant.turns")) == {(("synapse.assistant.status", "unavailable"),)}
    assert rounds(t) == [(1, 2)]


def test_a_crash_before_any_paid_call_observes_no_rounds(t, env):
    run(env, Model([RuntimeError("boom")]))
    assert rounds(t) == []


def test_main_sets_up_metrics_for_the_service(monkeypatch):
    calls = []
    monkeypatch.setattr(otel, "setup", lambda *a, **k: calls.append((a, k)))
    monkeypatch.setattr(assistant_main, "setup_tracing", lambda env: None)  # tests/test_studio_assistant_tracing.py covers it
    stop = threading.Event()
    stop.set()
    env = {"STUDIO_URL": "http://studio:8804", "OTEL_EXPORTER_OTLP_ENDPOINT": "http://c:4318"}
    assert assistant_main.main(env, stop=stop) == 0
    assert calls == [(("studio-assistant", env), {})]


def test_a_model_outage_is_unavailable_and_no_cap(t, env):
    run(env, Model([ModelUnavailable("down")]))
    assert set(series(t, "synapse.assistant.turns")) == {(("synapse.assistant.status", "unavailable"),)}
    assert points(t, "synapse.assistant.cap_hits") == []


NAMES = ("synapse.assistant.turns", "synapse.assistant.counted_tokens", "synapse.assistant.cap_hits", "synapse.assistant.tool_rounds")


def test_a_turn_without_a_span_has_no_exemplar(t, env):
    run(env, Model([read(), say()]), replace(env.limits, turn_tool_calls=1))  # one cap hit too
    data = t.reader.get_metrics_data()
    assert all(exemplars(data, name) == [] for name in NAMES)


def test_assistant_metric_exemplar_is_the_turn_trace(t, env, mem):
    provider, _ = mem
    with provider.get_tracer("t").start_as_current_span("assistant.turn") as span:
        run(env, Model([read(), say()]), replace(env.limits, turn_tool_calls=1))
    data = t.reader.get_metrics_data()
    for name in NAMES:
        assert {e.trace_id for e in exemplars(data, name)} == {span.get_span_context().trace_id}
