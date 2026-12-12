"""Code-review finding 17: a failed token mint must not bar the agent; one bad row must not stall the whole tick."""
import pytest

from tests.test_escalation_engine import CALL, Env, Hooks
from synapse.escalation.model import MediaUnavailable


def test_a_failed_mint_puts_the_offer_back_and_keeps_the_agent_ready(tmp_path):
    env = Env(tmp_path / "m.db", hooks=Hooks(fail_mint=True))
    env.sign_in("u1")
    r = env.trigger()
    env.eng.tick()
    with pytest.raises(MediaUnavailable):
        env.eng.accept("u1", r.eid)
    e = env.store.get(r.eid)
    assert e.state == "queued" and e.declined_by == ()
    assert env.store.presence("u1").state == "ready"
    env.t += 60  # past any ring: the agent is not barred by a missed offer
    env.eng.tick()
    assert env.store.presence("u1").reason != "missed_offer"


def test_one_bad_row_does_not_roll_back_the_rest_of_the_tick(tmp_path, monkeypatch):
    from tests.test_escalation_engine import CALL2
    env = Env(tmp_path / "t.db", hooks=Hooks())
    env.sign_in("u1")
    env.sign_in("u2")
    a, b = env.trigger(CALL), env.trigger(CALL2)
    env.eng.tick()
    assert {env.store.get(a.eid).state, env.store.get(b.eid).state} == {"offered"}
    real = env.eng._move

    def poisoned(op, e, ev):
        if e.eid == a.eid:
            raise ValueError("row no longer valid")
        return real(op, e, ev)

    monkeypatch.setattr(env.eng, "_move", poisoned)
    env.t += 60  # both rings are over
    env.eng.tick()  # must not raise
    assert env.store.get(a.eid).state == "offered"  # the bad row is skipped, left as it was
    assert env.store.get(b.eid).state == "queued"  # the healthy row's ring expiry was kept
