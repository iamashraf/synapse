import hashlib
import threading
from dataclasses import replace

import pytest

from synapse.audit.chain import AuditUnavailable
from synapse.studio.activeset import builtin_activeset
from synapse.studio.audit import StudioAudit, StudioUnavailable
from synapse.studio.blocks.common import BlockIssue, canonical_json
from synapse.studio.ops import Actor, Refused, Studio
from synapse.studio.store import KINDS, RevConflict, Store

NOW = 10_000.0
ALICE = Actor("alice", "admin", "browser", NOW - 10)
BOB = Actor("bob", "admin", "browser", NOW - 10)
CAROL = Actor("carol", "admin", "browser", NOW - 10)
OWNER = Actor("user", "admin", "shell", None)
RUNNER = Actor("runner", "runner", "browser", None)
BODY = {"title": "one"}


class Chain:
    service = "studio"

    def __init__(self):
        self.events, self.down = [], False

    def write(self, event):
        if self.down:
            raise AuditUnavailable("OSError")
        self.events.append(event)


class Env:
    """A Studio over a real store with a stub chain, fake validators, a settable active set and a settable pool."""

    def __init__(self, tmp_path, mode="auto"):
        self.store, self.chain, self.pool = Store(tmp_path / "s.db"), Chain(), set()
        self.active = builtin_activeset()
        self.issues = {}
        self.validators = {k: (lambda body, a, k=k: self.issues.get(k, [])) for k in KINDS}
        self.s = Studio(self.store, StudioAudit(self.chain), self.validators, lambda: frozenset(self.pool),
                        lambda: self.active, owner_os_user="user", mode=mode, clock=lambda: NOW)

    def candidate(self, kind="template", name="t_one", body=BODY, *, locks=None, who=ALICE):
        d = self.store.get_draft(kind, name) or self.store.create_draft(kind, name, body, actor=who.user)
        return self.s.submit(kind, name, expected_rev=d.rev, locks=locks, subject=who)

    def gate(self, v, status="passed", **over):
        a = self.active
        report = {"catalogue_sha256": a.catalogue_sha256, "floor_sha256": a.floor_sha256, "packs_sha256": a.packs_sha256,
                  "score": 1} | over
        sha = hashlib.sha256(canonical_json(report)).hexdigest()
        self.s.set_gate(v.kind, v.name, v.version, status=status, report_sha=sha, report=report, subject=RUNNER)
        return sha

    def ready(self, v, *, r1=False, approvers=(ALICE,)):
        self.gate(v)
        for a in approvers:
            if v.kind == "agent":
                self.store.record_impact_seen(v.kind, v.name, v.version, a.user)
            self.s.approve(v.kind, v.name, v.version, subject=a)
        if r1:
            self.s.cosign(v.kind, v.name, v.version, sha=v.sha256, subject=OWNER)
        return v

    def live(self, kind="template", name="t_one", body=BODY, **kw):
        v = self.ready(self.candidate(kind, name, body), **kw)
        return self.s.activate(kind, name, v.version, subject=ALICE)


@pytest.fixture
def env(tmp_path):
    e = Env(tmp_path)
    yield e
    e.store.close()


def refused(code, fn):
    with pytest.raises(Refused) as e:
        fn()
    assert e.value.code == code
    return e.value


def act(env, v, who=ALICE):
    return lambda: env.s.activate(v.kind, v.name, v.version, subject=who)


def test_submit_invalid_creates_no_version(env):
    env.issues["template"] = [BlockIssue("bad", "title", "no")]
    env.store.create_draft("template", "t_one", BODY, actor="alice")
    refused("invalid", lambda: env.s.submit("template", "t_one", expected_rev=1, subject=ALICE))
    assert env.store.list_versions("template", "t_one", after=None, limit=10).items == ()
    assert env.store.get_draft("template", "t_one").last_validation["ok"] is False


def test_submit_stale_rev_refused(env):
    env.store.create_draft("template", "t_one", BODY, actor="alice")
    with pytest.raises(RevConflict):
        env.s.submit("template", "t_one", expected_rev=5, subject=ALICE)
    assert env.chain.events[-1].reason == "stale revision" and env.chain.events[-1].decision == "error"


def test_edit_after_submit_leaves_candidate_untouched(env):
    v = env.candidate()
    env.store.put_draft("template", "t_one", {"title": "two"}, expected_rev=1, actor="alice")
    assert env.store.get_version("template", "t_one", "v001") == v and v.state == "candidate"


def test_activate_without_gate_refused(env):
    refused("gate_missing", act(env, env.candidate()))


def test_activate_with_failed_gate_refused(env):
    v = env.candidate()
    env.gate(v, "failed")
    refused("gate_failed", act(env, v))


def test_activate_with_gate_for_other_sha_refused(env):
    v = env.candidate()
    env.store.put_gate(v.kind, v.name, v.version, status="passed", version_sha="e" * 64, report_sha="f" * 64, report={},
                       catalogue_sha256=env.active.catalogue_sha256, floor_sha256=env.active.floor_sha256,
                       packs_sha256=env.active.packs_sha256)
    refused("gate_stale", act(env, v))


@pytest.mark.parametrize("field", ["catalogue_sha256", "floor_sha256", "packs_sha256"])
def test_activate_with_changed_hash_refused(env, field):
    v = env.ready(env.candidate())
    env.active = replace(env.active, **{field: "0" * 64})
    refused("gate_stale", act(env, v))


def test_activate_without_approval_refused(env):
    v = env.candidate()
    env.gate(v)
    e = refused("approval", act(env, v))
    assert e.missing == ("fresh_stepup",)


def test_approve_before_gate_refused(env):
    v = env.candidate()
    refused("gate_missing", lambda: env.s.approve(v.kind, v.name, v.version, subject=ALICE))


def test_self_approval_refused_and_audited_when_pool_nonempty(env):
    env.pool = {"bob"}
    v = env.candidate("agent", "a_one")
    env.gate(v)
    refused("self_approval", lambda: env.s.approve(v.kind, v.name, v.version, subject=ALICE))
    assert env.store.approvals(v.kind, v.name, v.version) == []
    last = env.chain.events[-1]
    assert (last.kind, last.decision, last.reason) == ("outcome", "error", "self approval refused")


@pytest.mark.parametrize("kind", ["guardrail", "tool", "policy"])
def test_author_never_approves_a_guardrail_tool_or_policy_even_at_r0(env, kind):
    v = env.candidate(kind, "g_one")
    env.gate(v)
    refused("self_approval", lambda: env.s.approve(kind, "g_one", v.version, subject=ALICE))
    env.s.approve(kind, "g_one", v.version, subject=BOB)
    assert env.s.activate(kind, "g_one", v.version, subject=BOB).state == "active"


@pytest.mark.parametrize("kind,body", [("guardrail", {"screen": "strict"}), ("template", BODY), ("agent", {"grants": []})])
def test_after_a_retire_the_old_version_is_no_parent_and_the_author_never_approves(env, kind, body):
    env.pool = {"alice", "bob", "carol"}
    old = env.live(kind, "x_one", body, approvers=(BOB,), r1=kind == "agent")
    env.s.retire(kind, "x_one", old.version, reason_code="old", subject=ALICE)
    assert env.s._parent(old) is None
    v = env.candidate(kind, "x_one", body)  # an identical body: R0 by diff, still no author approval
    env.gate(v)
    if kind == "agent":
        env.store.record_impact_seen(kind, "x_one", v.version, "alice")
    refused("self_approval", lambda: env.s.approve(kind, "x_one", v.version, subject=ALICE))
    assert env.s._rule(v).needs[0] == ("browser", "other")


def test_a_disabled_active_version_is_no_parent_either(env):
    old = env.live("template", "t_one")
    env.s.disable("template", "t_one", old.version, reason_code="incident", subject=ALICE)
    assert env.s._parent(env.candidate("template", "t_one", {"title": "two"})) is None


def test_single_signer_path_activates_with_browser_and_shell(env):
    v = env.ready(env.candidate("agent", "a_one"), r1=True)
    assert env.s.activate(v.kind, v.name, v.version, subject=ALICE).state == "active"


def test_r1_without_shell_cosign_refused(env):
    v = env.ready(env.candidate("agent", "a_one"))
    assert refused("approval", act(env, v)).missing == ("shell_cosign",)


def test_two_person_path_activates_with_two_users(tmp_path):
    e = Env(tmp_path, mode="two_person")
    e.pool = {"bob", "carol"}
    v = e.ready(e.candidate("agent", "a_one"), approvers=(BOB, CAROL))
    assert e.s.activate(v.kind, v.name, v.version, subject=BOB).state == "active"
    one = e.ready(e.candidate("agent", "a_two"), approvers=(BOB,))
    refused("approval", act(e, one))
    e.store.close()


def test_agent_needs_impact_seen(env):
    v = env.candidate("agent", "a_one")
    env.gate(v)
    env.s.approve(v.kind, v.name, v.version, subject=ALICE)
    env.s.cosign(v.kind, v.name, v.version, sha=v.sha256, subject=OWNER)
    refused("shared_impact_unseen", act(env, v))


def test_revalidate_refuses_a_body_that_no_longer_validates(env):
    v = env.ready(env.candidate())
    env.issues["template"] = [BlockIssue("bad", "title", "no")]
    refused("revalidate", act(env, v))


def test_edit_of_stored_body_between_approval_and_activate_refused(env, monkeypatch):
    v = env.ready(env.candidate())
    real = env.store.get_version
    monkeypatch.setattr(env.store, "get_version", lambda k, n, ver: replace(real(k, n, ver), body={"title": "evil"}))
    refused("hash", act(env, v))
    monkeypatch.undo()
    assert real(v.kind, v.name, v.version).state == "candidate"


def test_activate_not_candidate_refused(env):
    v = env.live()
    refused("state", act(env, v))


def test_activate_retires_previous_as_superseded(env):
    env.live()
    env.store.put_draft("template", "t_one", {"title": "two"}, expected_rev=1, actor="alice")
    v2 = env.ready(env.candidate())
    env.s.activate("template", "t_one", v2.version, subject=ALICE)
    v1 = env.store.get_version("template", "t_one", "v001")
    assert (v1.state, v1.retired_reason) == ("retired", "superseded")
    assert env.store.get_version("template", "t_one", "v002").state == "active"


def test_exactly_one_active_after_activate(env):
    env.live()
    env.store.put_draft("template", "t_one", {"title": "two"}, expected_rev=1, actor="alice")
    env.s.activate("template", "t_one", env.ready(env.candidate()).version, subject=ALICE)
    vs = env.store.list_versions("template", "t_one", after=None, limit=10).items
    assert [v.state for v in vs].count("active") == 1


def _two_versions(env):
    env.live()
    env.store.put_draft("template", "t_one", {"title": "two"}, expected_rev=1, actor="alice")
    env.s.activate("template", "t_one", env.ready(env.candidate()).version, subject=ALICE)


def test_retire_active_version(env):
    v = env.live()
    out = env.s.retire(v.kind, v.name, v.version, reason_code="old", subject=ALICE)
    assert (out.state, out.retired_reason) == ("retired", "retired")
    refused("state", lambda: env.s.retire(v.kind, v.name, v.version, reason_code="old", subject=ALICE))


@pytest.mark.parametrize("kind,name", [("guardrail", "g_one"), ("policy", "p_one"), ("tool", "t_one")])
def test_retire_refused_while_an_active_agent_uses_the_block(env, kind, name):
    blk = env.live(kind, name, BODY, approvers=(BOB,))
    agent = env.live("agent", "a_one", {"grants": [name] if kind == "tool" else [], "guardrail": name if kind == "guardrail" else None,
                                        "policies": [name] if kind == "policy" else []}, r1=True)
    e = refused("in_use", lambda: env.s.retire(kind, name, blk.version, reason_code="old", subject=ALICE))
    assert [i.path for i in e.issues] == ["agent:a_one"]
    assert env.store.active_version(kind, name).version == blk.version
    env.s.retire("agent", "a_one", agent.version, reason_code="old", subject=ALICE)
    assert env.s.retire(kind, name, blk.version, reason_code="old", subject=ALICE).state == "retired"


def test_activation_refuses_a_flow_lock_the_bundle_writer_would_refuse(env):
    f2 = env.live("flow", "f_two", BODY, r1=True)
    v = env.ready(env.candidate("flow", "f_one", BODY, locks={"flow:f_two": {"version": f2.version, "sha256": f2.sha256}}), r1=True)
    refused("lock_unresolved", act(env, v))
    assert env.store.get_version("flow", "f_one", v.version).state == "candidate"


def test_activation_accepts_a_policy_lock(env):
    p = env.live("policy", "p_one", BODY, approvers=(BOB,))
    v = env.ready(env.candidate("flow", "f_one", BODY, locks={"policy:p_one": {"version": p.version, "sha256": p.sha256}}), r1=True)
    assert env.s.activate("flow", "f_one", v.version, subject=ALICE).state == "active"


def test_disable_sets_flag_and_never_unsets(env):
    v = env.live()
    assert env.s.disable(v.kind, v.name, v.version, reason_code="breach", subject=ALICE).disabled
    env.s.disable(v.kind, v.name, v.version, reason_code="breach", subject=ALICE)
    env.s.retire(v.kind, v.name, v.version, reason_code="done", subject=ALICE)
    assert env.store.get_version(v.kind, v.name, v.version).disabled
    refused("state", lambda: env.s.disable(v.kind, v.name, v.version, reason_code="x", subject=ALICE))


def test_kill_switch_toggles_meta_and_bumps_desired_seq(env):
    assert env.store.meta_get("desired_seq") is None
    env.s.kill_switch(True, reason_code="incident", subject=ALICE)
    assert env.store.meta_get("kill_switch") == "1" and env.store.meta_get("desired_seq") == "1"
    env.s.kill_switch(False, reason_code="clear", subject=ALICE)
    assert env.store.meta_get("kill_switch") == "0" and env.store.meta_get("desired_seq") == "2"
    assert [e.reason for e in env.chain.events if e.kind == "outcome"] == ["kill switch on", "kill switch off"]


def test_activate_bumps_desired_seq_and_writes_transitions(env):
    v = env.live()
    assert env.store.meta_get("desired_seq") == "1"
    assert [(t.from_state, t.to_state, t.op) for t in env.store.transitions(v.kind, v.name)] == [
        (None, "candidate", "submit"), ("candidate", "active", "activate")]


def test_every_operation_writes_attempt_and_outcome_rows_with_ref_and_sha(env):
    v = env.live()
    env.s.disable(v.kind, v.name, v.version, reason_code="x", subject=ALICE)
    env.s.retire(v.kind, v.name, v.version, reason_code="x", subject=ALICE)
    r = env.candidate("template", "t_two")
    env.s.reject(r.kind, r.name, r.version, reason_code="no", subject=BOB)
    ev = env.chain.events
    assert [e.kind for e in ev] == ["attempt", "outcome"] * (len(ev) // 2)
    assert all(e.ref and e.sha for e in ev)
    assert [e.action for e in ev[::2]] == ["studio.submit", "studio.gate", "studio.approve", "studio.activate",
                                           "studio.disable", "studio.retire", "studio.submit", "studio.reject"]
    assert ev[0].ref == "block:t_one" and ev[6 * 2 - 2].ref == "block:t_one@v001"
    assert {e.decision for e in ev if e.kind == "outcome"} == {"ok"}


def test_refused_activation_audits_error_with_reason(env):
    v = env.candidate()
    refused("gate_missing", act(env, v))
    assert env.chain.events[-1].decision == "error"


def test_operation_refused_when_audit_unavailable_changes_nothing(env):
    v = env.ready(env.candidate())
    env.chain.down = True
    with pytest.raises(StudioUnavailable):
        env.s.activate(v.kind, v.name, v.version, subject=ALICE)
    with pytest.raises(StudioUnavailable):
        env.s.kill_switch(True, reason_code="x", subject=ALICE)
    assert env.store.get_version(v.kind, v.name, v.version).state == "candidate"
    assert env.store.meta_get("kill_switch") is None and env.store.meta_get("desired_seq") is None


def test_flow_activation_needs_locked_blocks_unchanged(env):
    a = env.live("agent", "a_one", r1=True)
    lock = {"agent:a_one": {"version": a.version, "sha256": a.sha256}}
    ok = env.ready(env.candidate("flow", "f_one", {"steps": 1}, locks=lock), r1=True)
    assert env.s.activate("flow", "f_one", ok.version, subject=ALICE).state == "active"
    bad = env.ready(env.candidate("flow", "f_two", {"steps": 1},
                                  locks={"agent:a_one": {"version": a.version, "sha256": "0" * 64}}), r1=True)
    refused("lock_stale", act(env, bad))
    env.s.retire("agent", "a_one", a.version, reason_code="gone", subject=ALICE)
    refused("lock_stale", act(env, env.ready(env.candidate("flow", "f_three", {"steps": 1}, locks=lock), r1=True)))


def test_reject_is_terminal(env):
    v = env.candidate()
    env.gate(v)
    out = env.s.reject(v.kind, v.name, v.version, reason_code="unclear", subject=BOB)
    assert out.state == "rejected"
    refused("state", act(env, v))
    refused("state", lambda: env.s.approve(v.kind, v.name, v.version, subject=ALICE))
    refused("state", lambda: env.s.reject(v.kind, v.name, v.version, reason_code="again", subject=BOB))


def test_reject_code_must_be_a_code(env):
    v = env.candidate()
    with pytest.raises(Exception):
        env.s.reject(v.kind, v.name, v.version, reason_code="free text, with spaces", subject=BOB)
    assert env.store.get_version(v.kind, v.name, v.version).state == "candidate"


def test_cosign_by_non_owner_refused(env):
    v = env.candidate("agent", "a_one")
    env.gate(v)
    for who in (Actor("mallory", "admin", "shell", None), Actor("user", "admin", "browser", NOW - 1), ALICE):
        refused("not_permitted", lambda who=who: env.s.cosign(v.kind, v.name, v.version, sha=v.sha256, subject=who))
    refused("hash", lambda: env.s.cosign(v.kind, v.name, v.version, sha="0" * 64, subject=OWNER))
    assert env.store.approvals(v.kind, v.name, v.version) == []


def test_set_gate_report_sha_must_match_report(env):
    v = env.candidate()
    refused("hash", lambda: env.s.set_gate(v.kind, v.name, v.version, status="passed", report_sha="0" * 64,
                                           report={"a": 1}, subject=RUNNER))
    assert env.store.get_gate(v.kind, v.name, v.version) is None
    sha = hashlib.sha256(canonical_json({"a": 1})).hexdigest()
    env.s.set_gate(v.kind, v.name, v.version, status="passed", report_sha=sha, report={"a": 1}, subject=RUNNER)
    g = env.store.get_gate(v.kind, v.name, v.version)
    assert (g.status, g.version_sha, g.report_sha) == ("passed", v.sha256, sha)


def test_concurrent_activate_one_wins(env):
    v = env.ready(env.candidate())
    gate, out = threading.Barrier(2), []

    def go():
        gate.wait()
        try:
            env.s.activate(v.kind, v.name, v.version, subject=ALICE)
            out.append("ok")
        except Refused as e:
            out.append(e.code)

    ts = [threading.Thread(target=go) for _ in range(2)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert sorted(out) == ["ok", "state"] and env.store.meta_get("desired_seq") == "1"


def test_every_editor_is_an_author_not_an_other_approver(env):
    env.pool = {"alice", "bob", "carol"}
    d = env.store.create_draft("guardrail", "g_one", BODY, actor="bob")
    d = env.store.put_draft("guardrail", "g_one", {"title": "loosened"}, expected_rev=d.rev, actor="alice")
    v = env.s.submit("guardrail", "g_one", expected_rev=d.rev, subject=BOB)
    assert v.created_by == "bob" and set(v.editors) == {"alice", "bob"}
    env.gate(v)
    refused("self_approval", lambda: env.s.approve("guardrail", "g_one", v.version, subject=ALICE))


TOOL = {"name": "t_one", "impl": "list_cards", "title": "one", "config": {"min_tier": "voice_verified", "max_calls": 1}}


def _tool_and_agent(env):
    env.live("tool", "t_one", TOOL, approvers=(BOB,))
    return env.live("agent", "a_one", {"grants": ["t_one"]}, r1=True)


def test_a_tool_tier_raise_keeps_the_agent_active_and_marks_it_for_regate(env):
    agent = _tool_and_agent(env)
    env.issues["agent"] = [BlockIssue("entry_tier_below_grants", "entry_tier", "x")]
    v2 = env.ready(env.candidate("tool", "t_one", {**TOOL, "title": "two"}), approvers=(BOB,))
    assert env.s.activate("tool", "t_one", v2.version, subject=ALICE).state == "active"
    assert env.store.active_version("agent", "a_one").version == agent.version
    assert env.store.active_version("agent", "a_one").regate is True
    assert [(t.op, t.reason) for t in env.store.transitions("agent", "a_one")][-1] == ("regate", "tool:t_one@v002")


def test_a_supersede_that_breaks_an_active_agent_otherwise_is_refused_in_use(env):
    _tool_and_agent(env)
    env.issues["agent"] = [BlockIssue("guardrail_unknown", "guardrail", "x")]
    v2 = env.ready(env.candidate("tool", "t_one", {**TOOL, "title": "two"}), approvers=(BOB,))
    e = refused("in_use", act(env, v2))
    assert [i.path for i in e.issues] == ["agent:a_one"] and env.store.active_version("tool", "t_one").version == "v001"


def test_rollback_candidate_is_a_new_candidate_from_the_old_body_and_goes_the_normal_way(env):
    _two_versions(env)
    v = env.s.rollback_candidate("template", "t_one", "v001", subject=ALICE)
    assert (v.version, v.state, v.body) == ("v003", "candidate", BODY)
    assert env.store.active_version("template", "t_one").version == "v002"  # nothing is restored in place
    refused("gate_missing", act(env, v))


def test_history_check_sees_a_retired_version_hidden_by_150_junk_candidates(env):
    env.pool = {"alice", "bob"}
    env.store.create_draft("template", "t_one", BODY, actor="alice")
    for _ in range(150):
        env.store.add_version("template", "t_one", BODY, parent=None, locks=None, compiled_sha256=None, actor="alice")
    env.store.set_state("template", "t_one", "v150", "retired", "old")
    v = env.candidate("template", "t_one", {"title": "two"})
    assert env.s._rule(v).needs[0] == ("browser", "other")


def _pre_v4(env, v):
    env.store._db.execute("UPDATE versions SET editors='[]' WHERE kind=? AND name=? AND version=?", (v.kind, v.name, v.version))


def test_a_version_with_no_recorded_editors_cannot_be_approved_or_activated(env):
    env.pool = {"bob", "carol"}
    v = env.candidate()
    _pre_v4(env, v)
    env.gate(v)
    refused("authors_unknown", lambda: env.s.approve(v.kind, v.name, v.version, subject=BOB))
    refused("authors_unknown", act(env, v, CAROL))


def test_a_pre_v4_draft_cannot_be_submitted_and_its_copy_keeps_the_original_author_out_of_approval(env):
    env.pool = {"bob", "carol"}
    d = env.store.create_draft("guardrail", "g_one", {"screen": "lax"}, actor="alice")
    env.store._db.execute("UPDATE drafts SET editors='[]'")  # a draft from before v4
    refused("authors_unknown", lambda: env.s.submit("guardrail", "g_one", expected_rev=d.rev, subject=BOB))
    d = env.store.put_draft("guardrail", "g_one", {"screen": "strict"}, expected_rev=d.rev, actor="bob")  # Bob copies it
    assert d.editors == ("alice", "bob")
    v = env.s.submit("guardrail", "g_one", expected_rev=d.rev, subject=BOB)
    env.gate(v)
    refused("self_approval", lambda: env.s.approve(v.kind, v.name, v.version, subject=ALICE))
    refused("self_approval", lambda: env.s.approve(v.kind, v.name, v.version, subject=BOB))
    env.s.approve(v.kind, v.name, v.version, subject=CAROL)


def test_rollback_candidate_from_a_pre_v4_version_carries_its_creator(env):
    env.pool = {"bob", "carol"}
    old = env.candidate()
    _pre_v4(env, old)
    v = env.s.rollback_candidate("template", "t_one", old.version, subject=BOB)
    assert v.editors == ("alice", "bob")


def test_rollback_candidate_keeps_the_old_authors_so_they_cannot_approve_as_other(env):
    env.pool = {"bob", "carol"}
    env.live("guardrail", "g_one", {"screen": "strict"}, approvers=(BOB,))
    env.store._db.execute("UPDATE drafts SET editors='[]'")  # a draft that lost its editor history
    v = env.s.rollback_candidate("guardrail", "g_one", "v001", subject=BOB)
    assert "alice" in v.editors
    env.gate(v)
    refused("self_approval", lambda: env.s.approve(v.kind, v.name, v.version, subject=ALICE))


def test_a_tier_raise_flags_the_dependent_template_and_flow_and_a_passed_gate_never_clears_it(env):
    agent = _tool_and_agent(env)
    env.validators["template"] = lambda body, a: (
        [BlockIssue("agent_unknown", "x", "x")] if body.get("uses") and a.agents is not env.active.agents else [])
    tpl = env.live("template", "t_uses", {"uses": "a_one"})
    other = env.live("template", "t_other", BODY)
    lock = {"agent:a_one": {"version": agent.version, "sha256": agent.sha256}}
    flow = env.s.activate("flow", "f_one", env.ready(env.candidate("flow", "f_one", BODY, locks=lock), r1=True).version, subject=ALICE)
    env.issues["agent"] = [BlockIssue("entry_tier_below_grants", "entry_tier", "x")]
    env.s.activate("tool", "t_one", env.ready(env.candidate("tool", "t_one", {**TOOL, "title": "two"}), approvers=(BOB,)).version,
                   subject=ALICE)
    flagged = lambda v: env.store.get_version(v.kind, v.name, v.version).regate  # noqa: E731
    assert [flagged(v) for v in (agent, tpl, flow, other)] == [True, True, True, False]
    refused("state", lambda: env.gate(agent))  # re-gating the same body cannot clear it
    assert flagged(agent) is True
    env.issues["agent"] = []
    v2 = env.s.activate("agent", "a_one", env.ready(env.candidate("agent", "a_one", {"grants": ["t_one"], "v": 2}), r1=True).version,
                        subject=ALICE)
    assert flagged(v2) is False


def _flow_locking(env, name, tool, ver):
    lock = {f"tool:{tool}": {"version": ver.version, "sha256": ver.sha256}}
    return env.s.activate("flow", name, env.ready(env.candidate("flow", name, BODY, locks=lock), r1=True).version, subject=ALICE)


def test_a_tier_raise_flags_flows_locking_any_lower_tier_version_with_no_agent_flagged(env):
    low = {**TOOL, "config": {"min_tier": "unverified", "max_calls": 1}}
    v1 = env.live("tool", "t_one", low, approvers=(BOB,))
    old = _flow_locking(env, "f_old", "t_one", v1)
    v2 = env.live("tool", "t_one", {**low, "title": "two"}, approvers=(BOB,))  # same tier: nothing is flagged
    cur = _flow_locking(env, "f_cur", "t_one", v2)
    assert not env.store.get_version("flow", "f_old", old.version).regate
    env.live("agent", "a_one", {"grants": ["t_one"]}, r1=True)  # the one grantee has no issue at the new tier
    d = env.store.get_draft("tool", "t_one")
    env.store.put_draft("tool", "t_one", {**TOOL, "title": "three"}, expected_rev=d.rev, actor="alice")
    env.s.activate("tool", "t_one", env.ready(env.candidate("tool", "t_one"), approvers=(BOB,)).version, subject=ALICE)
    flagged = lambda v: env.store.get_version(v.kind, v.name, v.version).regate  # noqa: E731
    assert flagged(old) and flagged(cur) and not flagged(env.store.active_version("agent", "a_one"))


def test_a_tier_raise_over_a_builtin_flags_the_flow_locked_to_v000_with_no_grantee(env):
    b = env.active.tools["check_verification"]
    cfg = {"min_tier": "voice_verified", "max_calls": 1}
    flow = env.s.activate("flow", "f_one", env.ready(env.candidate(
        "flow", "f_one", BODY, locks={"tool:check_verification": {"version": "v000", "sha256": b[0].sha256}}), r1=True).version, subject=ALICE)
    tool = {"name": "check_verification", "impl": b[1].impl, "title": "cv", "config": cfg}
    env.s.activate("tool", "check_verification", env.ready(env.candidate("tool", "check_verification", tool), approvers=(BOB,)).version,
                   subject=ALICE)
    assert env.store.get_version("flow", "f_one", flow.version).regate is True


def test_a_tier_raise_flags_nothing_until_it_is_activated(env):
    low = {**TOOL, "config": {"min_tier": "unverified", "max_calls": 1}}
    v1 = env.live("tool", "t_one", low, approvers=(BOB,))
    old = _flow_locking(env, "f_old", "t_one", v1)
    agent = env.live("agent", "a_one", {"grants": ["t_one"]}, r1=True)
    env.issues["agent"] = [BlockIssue("entry_tier_below_grants", "entry_tier", "x")]
    flagged = lambda v: env.store.get_version(v.kind, v.name, v.version).regate  # noqa: E731
    d = env.store.get_draft("tool", "t_one") or env.store.create_draft("tool", "t_one", low, actor="alice")
    d = env.store.put_draft("tool", "t_one", TOOL, expected_rev=d.rev, actor="alice")  # the raise, as a draft
    v2 = env.s.submit("tool", "t_one", expected_rev=d.rev, subject=ALICE)  # a candidate
    assert not (flagged(old) or flagged(agent))
    env.gate(v2)
    env.s.approve("tool", "t_one", v2.version, subject=BOB)
    assert not (flagged(old) or flagged(agent))  # gate and approval flag nothing either
    env.s.activate("tool", "t_one", v2.version, subject=ALICE)
    assert flagged(old) and flagged(agent)


def test_a_flow_lock_that_is_not_a_dict_is_skipped_by_the_tier_cascade(env):
    low = {**TOOL, "config": {"min_tier": "unverified", "max_calls": 1}}
    v1 = env.live("tool", "t_one", low, approvers=(BOB,))
    flow = env.store.add_version("flow", "f_one", BODY, parent=None, locks={"tool:t_one": "v001", "agent:x": 5},
                                 compiled_sha256=None, actor="alice")
    env.store.set_state("flow", "f_one", flow.version, "active", None)
    d = env.store.get_draft("tool", "t_one")
    env.store.put_draft("tool", "t_one", TOOL, expected_rev=d.rev, actor="alice")
    env.s.activate("tool", "t_one", env.ready(env.candidate("tool", "t_one"), approvers=(BOB,)).version, subject=ALICE)
    assert env.store.get_version("flow", "f_one", flow.version).regate is False


def test_rollback_candidate_keeps_every_old_editor_out_of_the_other_seat(env):
    env.pool = {"bob", "carol", "dan"}
    env.store.create_draft("guardrail", "g_one", {"screen": "lax"}, actor="alice")
    d = env.store.put_draft("guardrail", "g_one", {"screen": "strict"}, expected_rev=1, actor="dan")
    old = env.s.submit("guardrail", "g_one", expected_rev=d.rev, subject=ALICE)
    assert set(old.editors) == {"alice", "dan"}
    env.store._db.execute("UPDATE drafts SET editors='[]'")
    v = env.s.rollback_candidate("guardrail", "g_one", old.version, subject=BOB)
    env.gate(v)
    refused("self_approval", lambda: env.s.approve(v.kind, v.name, v.version, subject=Actor("dan", "admin", "browser", NOW - 10)))
    refused("self_approval", lambda: env.s.approve(v.kind, v.name, v.version, subject=ALICE))
