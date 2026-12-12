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
