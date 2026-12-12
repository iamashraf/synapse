"""A red team rerun of the live version: its claim, lease exhaustion and failed finish each leave an attempt and an outcome row."""
import pytest

from synapse.studio.ops import EVAL_LEASE, Refused
from test_agent_eval import ALICE, WORKER, studio  # noqa: F401
from test_red_team import ADMIN, attack
from test_red_team_phase2 import NOW_MODELS, go_live


def rows(studio, reason):
    return [e for e in studio.audit.chain.events if e.action == "studio.red_team_rerun" and e.reason == reason]


def queued(studio):
    go_live(studio, attack())
    studio.rerun_live("lost_card", subject=ADMIN)


def test_the_claim_writes_an_attempt_and_an_outcome_row(studio):
    queued(studio)
    job = studio.claim_eval(subject=WORKER)
    assert job and job["red_only"]
    assert [e.kind for e in studio.audit.chain.events if e.action == "studio.red_team_rerun"] == ["attempt", "outcome"]
    assert rows(studio, "red team rerun claimed")[0].kind == "outcome"


def test_a_failed_finish_is_audited(studio):
    queued(studio)
    job = studio.claim_eval(subject=WORKER)
    studio.finish_eval("lost_card", job["version"], None, subject=WORKER)
    assert [e.kind for e in rows(studio, "red team rerun failed")] == ["outcome"]


def test_lease_exhaustion_is_audited(studio):
    queued(studio)
    now = [1000.0]
    studio.clock = lambda: now[0]
    studio._rerun_save([{**studio._rerun_queue()[0], "at": now[0]}])
    for _ in range(3):
        assert studio.claim_eval(subject=WORKER)
        now[0] += EVAL_LEASE.total_seconds() + 1
    assert studio.claim_eval(subject=WORKER) is None
    assert [e.kind for e in rows(studio, "red team rerun lease exhausted")] == ["outcome"]
    assert [e["state"] for e in studio._rerun_queue()] == ["failed"]


def test_a_proposal_claim_is_not_made_when_the_audit_chain_is_down(tmp_path):
    from synapse.studio.audit import StudioUnavailable
    from test_studio_ops import Env
    env = Env(tmp_path)
    assert env.store.put_proposal_request("lost_card", ["f"], "adm-0101", "2000-01-01T00:00:00+00:00")
    env.chain.down = True
    with pytest.raises(StudioUnavailable):
        env.s.claim_proposal(subject=WORKER)
    env.chain.down = False
    assert env.s.claim_proposal(subject=WORKER)["name"] == "lost_card"  # still queued, not stuck running for the lease
