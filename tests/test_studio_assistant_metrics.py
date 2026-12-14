"""The Builder assistant's turn metrics: turns by status, counted tokens per turn, cap hits by cap name."""
from dataclasses import replace

import pytest

from synapse import otel
from synapse.providers.errors import ModelUnavailable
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


@pytest.mark.parametrize("cap", ["session_turns", "session_tokens", "daily_tokens", "turn_tool_calls", "wall_s"])
def test_each_cap_counts_by_name(t, env, cap):
    other = env.assistant.create_session("adm-0101", "admin")
    limits = env.limits
    if cap == "session_turns":
        env.assistant.add_usage(env.session.id, 0, turns=40)
    elif cap == "session_tokens":
        env.assistant.add_usage(env.session.id, 60_000, turns=0)
    elif cap == "daily_tokens":
        env.assistant.add_usage(other.id, 200_000, turns=0)
    else:
        limits = replace(limits, **{cap: 0})
    run(env, Model([read()]), limits)
    assert {k: p.value for k, p in series(t, "synapse.assistant.cap_hits").items()} == {(("synapse.cap", cap),): 1}
    assert {k: p.value for k, p in series(t, "synapse.assistant.turns").items()} == {(("synapse.assistant.status", "limit"),): 1}


def test_the_edge_stop_names_the_total_that_binds(t, env):
    """Under both caps but a call no longer fits: the tighter remaining total is the cap that ended it."""
    from synapse.evals.client import MAX_TOKENS
    other = env.assistant.create_session("adm-0101", "admin")
    env.assistant.add_usage(other.id, 200_000 - MAX_TOKENS + 1, turns=0)
    run(env, Model([read()]))
    assert set(series(t, "synapse.assistant.cap_hits")) == {(("synapse.cap", "daily_tokens"),)}


def test_a_crashed_turn_counts_as_unavailable(t, env):
    run(env, Model([RuntimeError("boom")]))
    assert {k: p.value for k, p in series(t, "synapse.assistant.turns").items()} == {(("synapse.assistant.status", "unavailable"),): 1}
    assert points(t, "synapse.assistant.counted_tokens") == [] and points(t, "synapse.assistant.cap_hits") == []


def test_a_model_outage_is_unavailable_and_no_cap(t, env):
    run(env, Model([ModelUnavailable("down")]))
    assert set(series(t, "synapse.assistant.turns")) == {(("synapse.assistant.status", "unavailable"),)}
    assert points(t, "synapse.assistant.cap_hits") == []


def test_assistant_metric_exemplar_is_the_turn_trace(t, env, mem):
    provider, _ = mem
    with provider.get_tracer("t").start_as_current_span("assistant.turn") as span:
        run(env, Model([read(), say()]))
    data = t.reader.get_metrics_data()
    for name in ("synapse.assistant.turns", "synapse.assistant.counted_tokens"):
        assert {e.trace_id for e in exemplars(data, name)} == {span.get_span_context().trace_id}
