"""Routing wired into the engine's tick: unset = today's idle-longest pick; routing_mode 1 = rules, 2 = rules then scored."""
import dataclasses

import pytest

from synapse.audit import reasons
from test_escalation_engine import CALL, CALL2, Env, Hooks, T0, doc_of


@pytest.fixture
def env(tmp_path):
    return Env(tmp_path / "e.db", hooks=Hooks())


def needs_cards(env, fallback=0):
    doc = doc_of(env.eng.routing())
    doc["queues"][0]["skills"] = ["cards"]
    doc["skill_fallback_s"] = fallback
    env.eng.save_routing(doc, actor="admin", reason="supervisor")


def two_agents(env):  # u1 is idle longest and has no skill; u2 has the skill
    env.sign_in("u1")
    env.t += 1
    env.sign_in("u2", skills=("cards",))


def offered(env, call=CALL):
    env.eng.tick()
    return env.row(call).offered_to


def routes(env):
    return [a.reason for a in env.audit if a.reason.startswith("route ")]


def test_unset_mode_is_todays_pick_idle_longest_and_no_route_audit(env):
    two_agents(env)
    needs_cards(env)
    env.trigger()
    assert offered(env) == "u1" and routes(env) == []


def test_rules_prefer_the_skilled_agent_and_audit_the_reason(env):
    two_agents(env)
    needs_cards(env)
    env.store.set_setting("routing_mode", 1)
    env.trigger()
    assert offered(env) == "u2" and routes(env) == ["route skill match"]
    assert set(routes(env)) <= set(reasons.REASONS)


def test_rules_fallback_when_nobody_has_the_skill(env):
    env.sign_in("u1")
    needs_cards(env)
    env.store.set_setting("routing_mode", 1)
    env.trigger()
    assert offered(env) == "u1" and routes(env) == ["route skill fallback"]


def test_rules_skip_an_agent_who_declined(env):
    two_agents(env)
    needs_cards(env)
    env.store.set_setting("routing_mode", 1)
    r = env.trigger()
    env.eng.tick()
    env.eng.decline("u2", r.eid)
    assert offered(env) == "u1"


def test_rules_count_open_calls_before_idle(env):
    env.sign_in("u1")
    env.trigger(CALL)
    env.eng.tick()
    env.eng.accept("u1", env.row(CALL).eid)
    env.eng.track_seen(CALL)  # u1 now owns a live call
    env.t += 1
    env.sign_in("u2")
    env.store.put_presence(dataclasses.replace(env.store.presence("u1"), state="ready", last_idle_at=None))
    env.store.set_setting("routing_mode", 1)
    env.trigger(CALL2)
    assert offered(env, CALL2) == "u2"


def history(env, owner, handle_s, n=20):
    base = env.row()
    for i in range(n):
        env.store.put(dataclasses.replace(base, eid=f"{owner}{i:03d}".ljust(12, "0"), call_id=f"{i:032x}", state="closed",
                                          owner=owner, offered_to=None, live_at=T0, ended_at=T0 + handle_s, outcome="done"))


def scored_setup(env):
    env.sign_in("u1")  # idle longest: rules would pick u1
    env.t += 1
    env.sign_in("u2")
    env.trigger()
    history(env, "u1", 3000)
    history(env, "u2", 30)
    for u in ("u1", "u2"):
        env.store.put_presence(dataclasses.replace(env.store.presence(u), last_idle_at=env.t - 7200))


def test_scored_prefers_the_faster_agent_with_enough_history(env):
    scored_setup(env)
    env.store.set_setting("routing_mode", 2)
    assert offered(env) == "u2" and routes(env) == ["route scored no skill needed"]


def test_scored_with_short_history_falls_back_to_rules_and_says_so(env):
    env.sign_in("u1")
    env.t += 1
    env.sign_in("u2")
    env.store.set_setting("routing_mode", 2)
    env.trigger()
    assert offered(env) == "u1" and routes(env) == ["route history short no skill needed"]


def test_rules_mode_ignores_history(env):
    scored_setup(env)
    env.store.set_setting("routing_mode", 1)
    assert offered(env) == "u1" and routes(env) == ["route no skill needed"]


def test_two_queued_calls_in_one_tick_get_two_different_agents(env):
    env.sign_in("u1")
    env.t += 1
    env.sign_in("u2")
    env.store.set_setting("routing_mode", 1)
    env.trigger(CALL)
    env.trigger(CALL2)
    env.eng.tick()
    assert {env.row(CALL).offered_to, env.row(CALL2).offered_to} == {"u1", "u2"}
