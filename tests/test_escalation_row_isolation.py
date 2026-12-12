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


def test_the_ticker_runs_the_service_alerts_without_anyone_watching():
    import time
    from synapse.callstate.staff_escalation import start_ticker

    class Eng:
        clock = staticmethod(time.time)

        def tick(self):
            return []

        def purge_text(self, cutoff):
            return 0

    seen = []
    stop = start_ticker(Eng(), 0.01, alerts=lambda: seen.append(1), alerts_every=0.0)
    time.sleep(0.2)
    stop()
    assert seen


def test_the_ticker_prunes_old_directive_rows_after_the_retention():
    import time
    from synapse.callstate.staff_escalation import DIRECTIVE_ROW_DAYS, start_ticker

    class Eng:
        clock = staticmethod(lambda: 1_000_000_000.0)
        cutoffs = []

        def tick(self):
            return []

        def purge_text(self, cutoff):
            return 0

        def purge_directive_rows(self, cutoff):
            self.cutoffs.append(cutoff)
            return 0

    eng = Eng()
    stop = start_ticker(eng, 0.01)
    time.sleep(0.2)
    stop()
    assert eng.cutoffs and eng.cutoffs[0] == 1_000_000_000.0 - DIRECTIVE_ROW_DAYS * 86400


def test_the_tracker_logs_each_raise_and_clear(caplog):
    from synapse.callstate.service_alerts import Tracker
    t = Tracker(clear_s=10)
    with caplog.at_level("INFO", logger="synapse.callstate.service_alerts"):
        t.update({"agent_unavailable": "no_agent"}, 0.0)
        t.update({"agent_unavailable": "no_agent"}, 1.0)  # still raised: no second line
        t.update({"agent_unavailable": None}, 2.0)
        t.update({"agent_unavailable": None}, 20.0)
    assert [r.getMessage() for r in caplog.records] == [
        "service alert raised: agent_unavailable (no_agent)", "service alert cleared: agent_unavailable"]
