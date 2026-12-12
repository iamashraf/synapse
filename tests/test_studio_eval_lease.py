"""A lapsed running eval is claimed a few times, then failed; a heartbeat keeps a long healthy run from being claimed twice."""
from datetime import UTC, datetime, timedelta

import pytest

from synapse.studio import agent_eval, bundle
from synapse.studio.audit import StudioAudit
from synapse.studio.ops import EVAL_LEASE, Studio
from synapse.studio.seed import seed
from synapse.studio.service import make_validators
from synapse.studio.store import Store
from test_agent_eval import ALICE, WORKER, candidate
from test_studio_ops import Chain


class Clock:
    t = datetime(2026, 1, 1, tzinfo=UTC)

    def __call__(self):
        return self.t


@pytest.fixture
def env(tmp_path):
    clock = Clock()
    store = Store(tmp_path / "studio.db", clock=clock)
    s = Studio(store, StudioAudit(Chain()), make_validators(store), lambda: bundle.store_activeset(store))
    seed(s)
    s.agent_eval = True
    v = candidate(s)
    s.run_gate("agent", "lost_card", v.version, subject=ALICE)
    yield s, clock, v.version
    store.close()


def lapse(clock):
    clock.t += EVAL_LEASE + timedelta(seconds=1)


def test_third_lapse_fails_the_gate_with_a_reason_and_the_fourth_claim_gets_nothing(env):
    s, clock, ver = env
    for n in (1, 2, 3):
        assert s.claim_eval(subject=WORKER)["version"] == ver
        assert s.store.gate_attempts("agent", "lost_card", ver) == n
        lapse(clock)
    assert s.claim_eval(subject=WORKER) is None
    g = s.store.get_gate("agent", "lost_card", ver)
    assert g.status == "failed" and g.report["model_eval"] == "error" and g.report["model_eval_reason"] == "lease_exhausted"
    assert s.claim_eval(subject=WORKER) is None


def test_the_cap_is_a_setting(env, monkeypatch):
    s, clock, ver = env
    monkeypatch.setenv("STUDIO_CLAIM_ATTEMPTS", "1")
    assert s.claim_eval(subject=WORKER)
    lapse(clock)
    assert s.claim_eval(subject=WORKER) is None
    assert s.store.get_gate("agent", "lost_card", ver).report["model_eval_reason"] == "lease_exhausted"


def test_a_heartbeat_renews_the_lease_so_a_long_run_is_not_claimed_twice(env):
    s, clock, ver = env
    attempt = s.claim_eval(subject=WORKER)["attempt"]
    assert attempt == 1
    for _ in range(4):  # two hours, a beat every 20 minutes
        clock.t += timedelta(minutes=20)
        assert s.heartbeat_eval("lost_card", ver, attempt)
        assert s.claim_eval(subject=WORKER) is None
    assert s.store.gate_attempts("agent", "lost_card", ver) == 1
    s.finish_eval("lost_card", ver, None, subject=WORKER)
    assert not s.heartbeat_eval("lost_card", ver, attempt)  # nothing runs now: the worker stops


def test_a_worker_whose_claim_lapsed_cannot_renew_the_new_claim(env):
    s, clock, ver = env
    first = s.claim_eval(subject=WORKER)["attempt"]
    lapse(clock)
    second = s.claim_eval(subject=WORKER)["attempt"]
    assert (first, second) == (1, 2)
    assert not s.heartbeat_eval("lost_card", ver, first)  # the old worker stops; it does not keep the new claim alive
    assert s.heartbeat_eval("lost_card", ver, second)


def test_a_finished_gate_queued_again_starts_counting_from_zero(env):
    s, clock, ver = env
    s.claim_eval(subject=WORKER)
    s.finish_eval("lost_card", ver, None, subject=WORKER)
    s.run_gate("agent", "lost_card", ver, subject=ALICE)
    assert s.store.gate_attempts("agent", "lost_card", ver) == 0


def test_the_worker_beats_while_it_runs_and_stops_after(env, monkeypatch):
    sent = []
    monkeypatch.setattr(agent_eval, "HEARTBEAT_EVERY", 0.01)

    def run(*a, **k):
        import time
        time.sleep(0.15)
        return {}

    monkeypatch.setattr(agent_eval, "run_scenarios", run)
    post = lambda path, body: ({"job": {"id": "agent_eval:x:v1", "name": "x", "record": {}, "attempt": 2}} if path == "/jobs/claim"
                               else sent.append(body))
    studio = type("S", (), {"post": staticmethod(post)})
    assert agent_eval.work_once(studio, lambda: {})
    beats = [b for b in sent if b == {"status": "heartbeat", "attempt": 2}]
    assert 2 <= len(beats) <= agent_eval.HEARTBEAT_MAX
    n = len(sent)
    import time
    time.sleep(0.05)
    assert len(sent) == n  # the thread is gone


def test_a_proposal_request_that_lapses_three_times_is_failed(env):
    s, clock, _ = env
    lease = lambda: (clock.t - timedelta(minutes=10)).isoformat()
    assert s.store.put_proposal_request("lost_card", ["f"], "adm-0101", lease())
    for _ in range(3):
        assert s.store.claim_proposal_request(lease())
        clock.t += timedelta(minutes=11)
    assert s.store.claim_proposal_request(lease()) is None
    assert s.store.put_proposal_request("lost_card", ["f"], "adm-0101", lease())  # failed: a new request is taken


def test_a_turn_job_that_lapses_three_times_is_abandoned(env):
    from synapse.studio.assistant.store import AssistantStore
    from synapse.studio.jobs import KIND, LEASE, JobStore
    s, clock, _ = env
    sid = AssistantStore(s.store, clock=clock).create_session("adm-0101", "admin").id
    js = JobStore(s.store, Chain(), clock=clock)
    jid = js.enqueue(sid, 1)
    for n in (1, 2, 3):
        assert js.claim(KIND, identity="w").attempt == n
        clock.t += LEASE + timedelta(seconds=1)
    assert js.claim(KIND, identity="w") is None
    assert js.get(jid).status == "abandoned"
