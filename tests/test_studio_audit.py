import pytest

from synapse.audit.chain import AuditUnavailable, Chain
from synapse.audit.keys import KeyRing, keygen
from synapse.audit.row import AuditRefused, SubjectRef
from synapse.audit.verify import verify_dir
from synapse.studio.audit import StudioAudit, StudioUnavailable

SUBJECT = SubjectRef(identity="studio", listener="internal", audience="control", user="u1", role="editor")
SHA = "c" * 64
CALL = "b" * 32


class Stub:
    service = "studio"

    def __init__(self, fail_at: int | None = None):
        self.events, self.fail_at = [], fail_at

    def write(self, event):
        if self.fail_at is not None and len(self.events) >= self.fail_at:
            raise AuditUnavailable("OSError")
        self.events.append(event)


def test_audited_writes_attempt_then_outcome():
    c = Stub()
    with StudioAudit(c).audited("studio.create", ref="block:alpha@v001", sha=SHA, subject=SUBJECT, rule_id="P61") as o:
        assert len(c.events) == 1
        o.ok("created")
    a, b = c.events
    assert (a.kind, a.decision, a.action, a.rule_id) == ("attempt", "allow", "studio.create", "P61")
    assert (b.kind, b.decision, b.reason, b.rule_id) == ("outcome", "ok", "created", "P61")
    for e in (a, b):
        assert e.ref == "block:alpha@v001" and e.sha == SHA and e.subject == SUBJECT


def test_system_actor_uses_p_sys_and_default_outcome_is_ok():
    c = Stub()
    with StudioAudit(c).audited("studio.publish", ref="bundle:b", sha=None, subject=SubjectRef()):
        pass
    assert [e.rule_id for e in c.events] == ["P-SYS", "P-SYS"]
    assert c.events[1].decision == "ok" and c.events[1].reason == "ok"


def test_refused_writes_an_error_outcome_with_its_rule():
    c = Stub()
    with StudioAudit(c).audited("studio.approve", ref="block:alpha@v001", sha=SHA, subject=SUBJECT) as o:
        o.refused("P43", "self approval refused")
    assert (c.events[1].decision, c.events[1].rule_id, c.events[1].reason) == ("error", "P43", "self approval refused")


def test_audited_attempt_failure_raises_before_block_runs():
    ran = []
    with pytest.raises(StudioUnavailable):
        with StudioAudit(Stub(fail_at=0)).audited("studio.create", ref=None, sha=None, subject=SUBJECT):
            ran.append(1)
    assert ran == []


def test_outcome_failure_after_the_block_does_not_undo_it():
    c, ran = Stub(fail_at=1), []
    with StudioAudit(c).audited("studio.create", ref=None, sha=None, subject=SUBJECT) as o:
        ran.append(1)
        o.ok("created")
    assert ran == [1] and len(c.events) == 1  # the attempt row stands


def test_audited_exception_writes_error_outcome_and_reraises():
    c = Stub()
    with pytest.raises(KeyError):
        with StudioAudit(c).audited("studio.activate", ref="flow:f", sha=SHA, subject=SUBJECT):
            raise KeyError("x")
    assert (c.events[1].decision, c.events[1].reason) == ("error", "not permitted")
    c = Stub()
    with pytest.raises(KeyError):
        with StudioAudit(c).audited("studio.activate", ref="flow:f", sha=SHA, subject=SUBJECT) as o:
            o.refused("P44", "stale hash")
            raise KeyError("x")
    assert (c.events[1].rule_id, c.events[1].reason) == ("P44", "stale hash")


def test_reason_must_be_registered(monkeypatch):
    monkeypatch.setenv("AUDIT_STRICT", "1")
    with pytest.raises(AuditRefused):
        with StudioAudit(Stub()).audited("studio.create", ref=None, sha=None, subject=SUBJECT) as o:
            o.ok("made it up")


def test_call_id_goes_in_and_comes_out_on_both_rows():
    c = Stub()
    with StudioAudit(c).audited("studio.create", ref=None, sha=None, subject=SUBJECT, call_id=CALL):
        pass
    assert [e.call_id for e in c.events] == [CALL, CALL]


def test_service_must_match_the_chain():
    with pytest.raises(ValueError):
        StudioAudit(Stub(), service="other")


def test_rows_land_in_a_real_chain_and_verify(tmp_path):
    keys = tmp_path / "keys"
    keygen(keys)
    chain = Chain("studio", tmp_path / "log", KeyRing(keys))
    a = StudioAudit(chain)
    with a.audited("studio.create", ref="block:alpha@v001", sha=SHA, subject=SUBJECT) as o:
        o.ok("created")
    with a.audited("studio.publish", ref="bundle:b", sha=None, subject=SubjectRef()):
        pass
    r = verify_dir(tmp_path / "log", chain.keys)
    assert r.ok and r.rows == 5
