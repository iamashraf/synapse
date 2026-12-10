"""Races in the escalation engine: parking a call for a person, offering it, and accepting it, from many threads at once."""
from race_util import race, race_ok
from synapse.escalation.engine import EscalationRefused
from test_escalation_engine import Env, Hooks

N = 8


def calls(n):
    return [f"{i:x}".rjust(32, "a") for i in range(n)]


def test_concurrent_triggers_for_one_call_park_one_escalation(tmp_path):
    for rnd in range(10):
        env = Env(tmp_path / f"e{rnd}.db", hooks=Hooks())
        env.sign_in("u1", "not_ready", "break")  # somebody is signed in, so the call is parked in the queue
        (call,) = calls(1)
        moved = race_ok(N, lambda i: env.trigger(call))
        assert len({m.eid for m in moved}) == 1 and moved[0].eid is not None  # every caller saw the same row
        assert len([e for e in env.store.all_open() if e.call_id == call]) == 1


def test_concurrent_ticks_offer_one_ready_agent_one_call_and_one_accept_wins(tmp_path):
    for rnd in range(10):
        hooks = Hooks()
        env = Env(tmp_path / f"e{rnd}.db", hooks=hooks)
        env.sign_in("u1")
        cs = calls(4)
        for c in cs:
            env.trigger(c)
        race_ok(N, lambda i: env.eng.tick())
        offered = [e for e in env.store.all_open() if e.state == "offered"]
        assert len(offered) == 1 and offered[0].offered_to == "u1"  # one agent, one call at a time
        assert len([e for e in env.store.all_open() if e.state == "queued"]) == len(cs) - 1
        assert env.store.presence("u1").state == "reserved"
        eid = offered[0].eid

        def accept(i):
            try:
                return env.eng.accept("u1", eid)
            except EscalationRefused as e:
                return e
        won = [r for r in race_ok(N, accept) if not isinstance(r, EscalationRefused)]
        assert len(won) == 1
        row = env.store.get(eid)
        assert (row.owner, row.state) == ("u1", "connecting")  # the person is joining the room; the other calls stay queued
        assert len([e for e in env.store.all_open() if e.state == "queued"]) == len(cs) - 1
        mints = [x for x in hooks.log if x[0] == "mint"]
        assert len(mints) - len([x for x in hooks.log if x[0] == "revoke"]) == 1  # every losing mint was revoked
