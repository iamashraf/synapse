import json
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

@pytest.fixture(autouse=True)
def _tightened_risk_table(tmp_path, monkeypatch):
    """The shipped table is single-person (all R0, ADR 0156 amendment). These tests cover the tightened path: the table an
    operator gets by setting the caller-facing types back to R1."""
    from synapse.studio import lifecycle
    t = {k: "R1" for k in ("agent.new", "agent.edit", "agent.after_disable", "tool.edit", "tool.after_disable", "guardrail.edit",
                           "guardrail.after_disable", "policy.edit", "policy.after_disable", "binding.bind", "binding.rebind")}
    t.update({k: "R0" for k in ("flow.new", "flow.edit", "flow.after_disable", "rollback")})
    p = tmp_path / "tight_risk_table.json"
    p.write_text(json.dumps(t))
    monkeypatch.setattr(lifecycle, "RISK_TABLE_PATH", p)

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

    def __init__(self, tmp_path, mode="second_person"):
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

    def ready(self, v, who=ALICE):
        """Gate passed and promoted to test by `who`, who also read the impact list of an agent. No approval: none is needed."""
        self.gate(v)
        if v.kind == "agent":
            self.store.record_impact_seen(v.kind, v.name, v.version, who.user)
        self.s.promote_test(v.kind, v.name, v.version, sha=v.sha256, subject=who)
        return v

    def live(self, kind="template", name="t_one", body=BODY):
        v = self.ready(self.candidate(kind, name, body))
        return go_live(self, v)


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
    return lambda: env.s.activate(v.kind, v.name, v.version, sha=v.sha256, subject=who)


SECOND = Actor("dora", "admin", "browser", NOW - 10)  # an admin who authors nothing in these tests


def go_live(env, v, who=ALICE):
    """Activate; a high-risk version first gets the second person's approval the release rule needs."""
    if env.s.approval(v, SECOND.user)["needed"] and not env.s.approval(v, SECOND.user)["ok"]:
        env.s.approve(v.kind, v.name, v.version, subject=SECOND)
    return act(env, v, who)()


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


def test_activate_needs_no_approval_but_needs_the_version_in_test(env):
    v = env.candidate()
    env.gate(v)
    refused("not_in_test", act(env, v))
    env.s.promote_test(v.kind, v.name, v.version, sha=v.sha256, subject=ALICE)
    assert go_live(env, v).state == "active" and env.store.approvals(v.kind, v.name, v.version) == []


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
    refused("self_approval", lambda: env.s.approve(kind, "g_one", v.version, subject=ALICE))  # the optional record keeps its rule
    env.s.promote_test(kind, "g_one", v.version, sha=v.sha256, subject=ALICE)
    assert go_live(env, v, ALICE).state == "active"  # but the author promotes with no approval at all


@pytest.mark.parametrize("kind,body", [("guardrail", {"screen": "strict"}), ("template", BODY), ("agent", {"grants": []})])
def test_after_a_retire_the_old_version_is_no_parent_and_the_author_never_approves(env, kind, body):
    env.pool = {"alice", "bob", "carol"}
    old = env.live(kind, "x_one", body)
    env.s.retire(kind, "x_one", old.version, sha=old.sha256, reason_code="old", subject=ALICE)
    assert env.s._parent(old) is None
    v = env.candidate(kind, "x_one", body)  # an identical body: R0 by diff, still no author approval
    env.gate(v)
    if kind == "agent":
        env.store.record_impact_seen(kind, "x_one", v.version, "alice")
    refused("self_approval", lambda: env.s.approve(kind, "x_one", v.version, subject=ALICE))
    assert env.s._rule(v).needs[0] == ("browser", "other")


def test_a_disabled_active_version_is_no_parent_either(env):
    old = env.live("template", "t_one")
    env.s.disable("template", "t_one", old.version, sha=old.sha256, reason_code="incident", subject=ALICE)
    assert env.s._parent(env.candidate("template", "t_one", {"title": "two"})) is None


def test_an_r1_agent_needs_a_second_person_and_the_author_cannot_be_it(env):
    v = env.ready(env.candidate("agent", "a_one"))
    e = refused("approval", act(env, v, ALICE))
    assert e.missing == ("second_approver",) and env.store.get_version(v.kind, v.name, v.version).state == "candidate"
    refused("self_approval", lambda: env.s.approve(v.kind, v.name, v.version, subject=ALICE))
    assert env.s.approval(v, "alice") == {"needed": True, "ok": False, "missing": ["second_approver"], "mine": True}
    env.s.approve(v.kind, v.name, v.version, subject=BOB)
    assert env.s.approval(v, "bob") == {"needed": True, "ok": True, "missing": [], "mine": False}
    assert act(env, v, ALICE)().state == "active"  # the author may take it live once a second person approved
    assert [t.op for t in env.store.transitions("agent", "a_one")][-2:] == ["approve", "activate"]


def test_an_r0_change_goes_live_with_one_admin_and_no_approval(env):
    v = env.ready(env.candidate())
    assert env.s.approval(v, "alice") == {"needed": False, "ok": True, "missing": [], "mine": True}
    assert act(env, v, ALICE)().state == "active" and env.store.approvals(v.kind, v.name, v.version) == []


def test_an_approval_holds_after_the_approvers_step_up_window_but_not_for_another_sha_or_gate(env):
    v = env.ready(env.candidate("agent", "a_one"))
    env.s.approve(v.kind, v.name, v.version, subject=BOB)
    env.s.clock = lambda: NOW + 3600  # an hour later: the approval was fresh when given
    assert env.s.approval(v, "alice")["ok"]
    env.gate(v, score=2)  # a new gate report: the approval was for the old one
    assert env.s.approval(v, "alice")["missing"] == ["second_approver", "hash_mismatch"]


def test_an_approval_with_a_stale_step_up_does_not_count(env):
    v = env.ready(env.candidate("agent", "a_one"))
    env.s.approve(v.kind, v.name, v.version, subject=replace(BOB, stepup_at=NOW - 400))  # the policy row refuses this first
    assert env.s.approval(v, "alice")["missing"] == ["fresh_stepup"]


def test_a_disable_then_a_new_version_is_high_risk_even_at_r0_by_diff(env):
    old = env.live("template", "t_one")
    env.s.disable("template", "t_one", old.version, sha=old.sha256, reason_code="incident", subject=ALICE)
    v = env.ready(env.candidate("template", "t_one", {"title": "two"}))
    assert refused("approval", act(env, v)).missing == ("second_approver",)


def test_a_shell_cosign_is_recorded_but_is_not_the_second_person(env):
    v = env.candidate("agent", "a_one")
    env.gate(v)
    env.s.cosign(v.kind, v.name, v.version, sha=v.sha256, subject=OWNER)
    env.ready(v)
    refused("approval", act(env, v))
    assert [a.channel for a in env.store.approvals(v.kind, v.name, v.version)] == ["shell"]


def test_two_person_mode_still_needs_two_others(tmp_path):
    e = Env(tmp_path, mode="two_person")
    e.pool = {"bob", "carol"}
    v = e.ready(e.candidate("agent", "a_one", who=BOB), BOB)
    refused("approval", act(e, v, BOB))
    e.store.close()


def test_agent_needs_the_promoter_to_have_read_the_impact_list(env):
    v = env.candidate("agent", "a_one")
    env.gate(v)
    env.s.promote_test(v.kind, v.name, v.version, sha=v.sha256, subject=ALICE)
    env.store.record_impact_seen(v.kind, v.name, v.version, "bob")  # someone else read it: not enough
    refused("shared_impact_unseen", act(env, v, ALICE))
    assert env.store.get_version(v.kind, v.name, v.version).state == "candidate"
    env.store.record_impact_seen(v.kind, v.name, v.version, "alice")
    assert go_live(env, v, ALICE).state == "active"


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
    go_live(env, v2, ALICE)
    v1 = env.store.get_version("template", "t_one", "v001")
    assert (v1.state, v1.retired_reason) == ("retired", "superseded")
    assert env.store.get_version("template", "t_one", "v002").state == "active"


def test_exactly_one_active_after_activate(env):
    env.live()
    env.store.put_draft("template", "t_one", {"title": "two"}, expected_rev=1, actor="alice")
    go_live(env, env.ready(env.candidate()), ALICE)
    vs = env.store.list_versions("template", "t_one", after=None, limit=10).items
    assert [v.state for v in vs].count("active") == 1


def _two_versions(env):
    env.live()
    env.store.put_draft("template", "t_one", {"title": "two"}, expected_rev=1, actor="alice")
    go_live(env, env.ready(env.candidate()), ALICE)


def test_retire_active_version(env):
    v = env.live()
    out = env.s.retire(v.kind, v.name, v.version, sha=v.sha256, reason_code="old", subject=ALICE)
    assert (out.state, out.retired_reason) == ("retired", "retired")
    refused("state", lambda: env.s.retire(v.kind, v.name, v.version, sha=v.sha256, reason_code="old", subject=ALICE))


@pytest.mark.parametrize("kind,name", [("guardrail", "g_one"), ("policy", "p_one"), ("tool", "t_one")])
def test_retire_refused_while_an_active_agent_uses_the_block(env, kind, name):
    blk = env.live(kind, name, BODY)
    agent = env.live("agent", "a_one", {"grants": [name] if kind == "tool" else [], "guardrail": name if kind == "guardrail" else None,
                                        "policies": [name] if kind == "policy" else []})
    e = refused("in_use", lambda: env.s.retire(kind, name, blk.version, sha=blk.sha256, reason_code="old", subject=ALICE))
    assert [i.path for i in e.issues] == ["agent:a_one"]
    assert env.store.active_version(kind, name).version == blk.version
    env.s.retire("agent", "a_one", agent.version, sha=agent.sha256, reason_code="old", subject=ALICE)
    assert env.s.retire(kind, name, blk.version, sha=blk.sha256, reason_code="old", subject=ALICE).state == "retired"


def test_activation_refuses_a_flow_lock_the_bundle_writer_would_refuse(env):
    f2 = env.live("flow", "f_two", BODY)
    v = env.ready(env.candidate("flow", "f_one", BODY, locks={"flow:f_two": {"version": f2.version, "sha256": f2.sha256}}))
    refused("lock_unresolved", act(env, v))
    assert env.store.get_version("flow", "f_one", v.version).state == "candidate"


def test_activation_accepts_a_policy_lock(env):
    p = env.live("policy", "p_one", BODY)
    v = env.ready(env.candidate("flow", "f_one", BODY, locks={"policy:p_one": {"version": p.version, "sha256": p.sha256}}))
    assert go_live(env, v, ALICE).state == "active"


def test_disable_sets_flag_and_never_unsets(env):
    v = env.live()
    assert env.s.disable(v.kind, v.name, v.version, sha=v.sha256, reason_code="breach", subject=ALICE).disabled
    env.s.disable(v.kind, v.name, v.version, sha=v.sha256, reason_code="breach", subject=ALICE)
    env.s.retire(v.kind, v.name, v.version, sha=v.sha256, reason_code="done", subject=ALICE)
    assert env.store.get_version(v.kind, v.name, v.version).disabled
    refused("state", lambda: env.s.disable(v.kind, v.name, v.version, sha=v.sha256, reason_code="x", subject=ALICE))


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
        (None, "candidate", "submit"), ("candidate", "candidate", "gate"), ("candidate", "candidate", "promote_test"),
        ("candidate", "active", "activate")]


def test_every_operation_writes_attempt_and_outcome_rows_with_ref_and_sha(env):
    v = env.live()
    env.s.disable(v.kind, v.name, v.version, sha=v.sha256, reason_code="x", subject=ALICE)
    env.s.retire(v.kind, v.name, v.version, sha=v.sha256, reason_code="x", subject=ALICE)
    r = env.candidate("template", "t_two")
    env.s.reject(r.kind, r.name, r.version, reason_code="no", subject=BOB)
    ev = env.chain.events
    assert [e.kind for e in ev] == ["attempt", "outcome"] * (len(ev) // 2)
    assert all(e.ref and e.sha for e in ev)
    assert [e.action for e in ev[::2]] == ["studio.submit", "studio.gate", "studio.promote_test", "studio.activate",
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
        go_live(env, v, ALICE)
    with pytest.raises(StudioUnavailable):
        env.s.kill_switch(True, reason_code="x", subject=ALICE)
    assert env.store.get_version(v.kind, v.name, v.version).state == "candidate"
    assert env.store.meta_get("kill_switch") is None and env.store.meta_get("desired_seq") is None


def test_flow_activation_needs_locked_blocks_unchanged(env):
    a = env.live("agent", "a_one")
    lock = {"agent:a_one": {"version": a.version, "sha256": a.sha256}}
    ok = env.ready(env.candidate("flow", "f_one", {"steps": 1}, locks=lock))
    assert go_live(env, ok, ALICE).state == "active"
    bad = env.ready(env.candidate("flow", "f_two", {"steps": 1},
                                  locks={"agent:a_one": {"version": a.version, "sha256": "0" * 64}}))
    refused("lock_stale", act(env, bad))
    env.s.retire("agent", "a_one", a.version, sha=a.sha256, reason_code="gone", subject=ALICE)
    refused("lock_stale", act(env, env.ready(env.candidate("flow", "f_three", {"steps": 1}, locks=lock))))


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
            go_live(env, v, ALICE)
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
    env.live("tool", "t_one", TOOL)
    return env.live("agent", "a_one", {"grants": ["t_one"]})


def test_a_tool_tier_raise_keeps_the_agent_active_and_marks_it_for_regate(env):
    agent = _tool_and_agent(env)
    env.issues["agent"] = [BlockIssue("entry_tier_below_grants", "entry_tier", "x")]
    v2 = env.ready(env.candidate("tool", "t_one", {**TOOL, "title": "two"}))
    assert go_live(env, v2, ALICE).state == "active"
    assert env.store.active_version("agent", "a_one").version == agent.version
    assert env.store.active_version("agent", "a_one").regate is True
    assert [(t.op, t.reason) for t in env.store.transitions("agent", "a_one")][-1] == ("regate", "tool:t_one@v002")


def test_a_supersede_that_breaks_an_active_agent_otherwise_is_refused_in_use(env):
    _tool_and_agent(env)
    env.issues["agent"] = [BlockIssue("guardrail_unknown", "guardrail", "x")]
    v2 = env.ready(env.candidate("tool", "t_one", {**TOOL, "title": "two"}))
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
    env.live("guardrail", "g_one", {"screen": "strict"})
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
    flow = go_live(env, env.ready(env.candidate("flow", "f_one", BODY, locks=lock)), ALICE)
    env.issues["agent"] = [BlockIssue("entry_tier_below_grants", "entry_tier", "x")]
    go_live(env, env.ready(env.candidate("tool", "t_one", {**TOOL, "title": "two"})), ALICE)
    flagged = lambda v: env.store.get_version(v.kind, v.name, v.version).regate  # noqa: E731
    assert [flagged(v) for v in (agent, tpl, flow, other)] == [True, True, True, False]
    refused("state", lambda: env.gate(agent))  # re-gating the same body cannot clear it
    assert flagged(agent) is True
    env.issues["agent"] = []
    v2 = go_live(env, env.ready(env.candidate("agent", "a_one", {"grants": ["t_one"], "v": 2})), ALICE)
    assert flagged(v2) is False


def _flow_locking(env, name, tool, ver):
    lock = {f"tool:{tool}": {"version": ver.version, "sha256": ver.sha256}}
    return go_live(env, env.ready(env.candidate("flow", name, BODY, locks=lock)), ALICE)


def test_a_tier_raise_flags_flows_locking_any_lower_tier_version_with_no_agent_flagged(env):
    low = {**TOOL, "config": {"min_tier": "unverified", "max_calls": 1}}
    v1 = env.live("tool", "t_one", low)
    old = _flow_locking(env, "f_old", "t_one", v1)
    v2 = env.live("tool", "t_one", {**low, "title": "two"})  # same tier: nothing is flagged
    cur = _flow_locking(env, "f_cur", "t_one", v2)
    assert not env.store.get_version("flow", "f_old", old.version).regate
    env.live("agent", "a_one", {"grants": ["t_one"]})  # the one grantee has no issue at the new tier
    d = env.store.get_draft("tool", "t_one")
    env.store.put_draft("tool", "t_one", {**TOOL, "title": "three"}, expected_rev=d.rev, actor="alice")
    go_live(env, env.ready(env.candidate("tool", "t_one")), ALICE)
    flagged = lambda v: env.store.get_version(v.kind, v.name, v.version).regate  # noqa: E731
    assert flagged(old) and flagged(cur) and not flagged(env.store.active_version("agent", "a_one"))


def test_a_tier_raise_over_a_builtin_flags_the_flow_locked_to_v000_with_no_grantee(env):
    b = env.active.tools["check_verification"]
    cfg = {"min_tier": "voice_verified", "max_calls": 1}
    flow = go_live(env, env.ready(env.candidate(
        "flow", "f_one", BODY, locks={"tool:check_verification": {"version": "v000", "sha256": b[0].sha256}})), ALICE)
    tool = {"name": "check_verification", "impl": b[1].impl, "title": "cv", "config": cfg}
    go_live(env, env.ready(env.candidate("tool", "check_verification", tool)), ALICE)
    assert env.store.get_version("flow", "f_one", flow.version).regate is True


def test_a_tier_raise_flags_nothing_until_it_is_activated(env):
    low = {**TOOL, "config": {"min_tier": "unverified", "max_calls": 1}}
    v1 = env.live("tool", "t_one", low)
    old = _flow_locking(env, "f_old", "t_one", v1)
    agent = env.live("agent", "a_one", {"grants": ["t_one"]})
    env.issues["agent"] = [BlockIssue("entry_tier_below_grants", "entry_tier", "x")]
    flagged = lambda v: env.store.get_version(v.kind, v.name, v.version).regate  # noqa: E731
    d = env.store.get_draft("tool", "t_one") or env.store.create_draft("tool", "t_one", low, actor="alice")
    d = env.store.put_draft("tool", "t_one", TOOL, expected_rev=d.rev, actor="alice")  # the raise, as a draft
    v2 = env.s.submit("tool", "t_one", expected_rev=d.rev, subject=ALICE)  # a candidate
    assert not (flagged(old) or flagged(agent))
    env.s.run_gate("tool", "t_one", v2.version, subject=ALICE)  # the gate's supersede dry run
    env.gate(v2)
    env.s.promote_test("tool", "t_one", v2.version, sha=v2.sha256, subject=ALICE)
    assert not (flagged(old) or flagged(agent))  # gate and promotion to test flag nothing either
    go_live(env, v2, ALICE)
    assert flagged(old) and flagged(agent)


def test_a_flow_lock_that_is_not_a_dict_is_skipped_by_the_tier_cascade(env):
    low = {**TOOL, "config": {"min_tier": "unverified", "max_calls": 1}}
    v1 = env.live("tool", "t_one", low)
    flow = env.store.add_version("flow", "f_one", BODY, parent=None, locks={"tool:t_one": "v001", "agent:x": 5},
                                 compiled_sha256=None, actor="alice")
    env.store.set_state("flow", "f_one", flow.version, "active", None)
    d = env.store.get_draft("tool", "t_one")
    env.store.put_draft("tool", "t_one", TOOL, expected_rev=d.rev, actor="alice")
    go_live(env, env.ready(env.candidate("tool", "t_one")), ALICE)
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


# -- 2026-11-28: gated promotion, no four-eyes (the same person may do every step)

def gate_run(env, v, who=ALICE):
    return env.s.run_gate(v.kind, v.name, v.version, subject=who)


def checks(g):
    return {c["id"]: c["ok"] for c in g.report["checks"]}


def test_run_gate_passes_a_valid_template_and_binds_the_report_to_the_active_set(env):
    v = env.candidate()
    g = gate_run(env, v)
    a = env.active
    assert g.status == "passed" and checks(g) == {"validate": True, "locks": True}
    assert g.report["model_eval"] == "not_run" and g.report["version_sha"] == v.sha256 == g.version_sha
    assert (g.catalogue_sha256, g.floor_sha256, g.packs_sha256) == (a.catalogue_sha256, a.floor_sha256, a.packs_sha256)
    assert g.report_sha == hashlib.sha256(canonical_json(g.report)).hexdigest()
    t = env.store.transitions(v.kind, v.name)[-1]
    assert (t.from_state, t.to_state, t.op, t.reason, t.actor) == ("candidate", "candidate", "gate", "passed", "alice")
    assert [(e.action, e.kind, e.reason) for e in env.chain.events[-2:]] == [
        ("studio.gate", "attempt", "allowed"), ("studio.gate", "outcome", "gate passed")]


def test_run_gate_fails_on_validator_issues(env):
    v = env.candidate()
    env.issues["template"] = [BlockIssue("bad", "title", "no")]
    g = gate_run(env, v)
    assert g.status == "failed" and checks(g)["validate"] is False
    assert env.store.transitions(v.kind, v.name)[-1].reason == "failed"
    refused("gate_failed", lambda: env.s.promote_test(v.kind, v.name, v.version, sha=v.sha256, subject=ALICE))


def test_run_gate_walks_a_flow_and_fails_one_that_does_not_load_or_leaves_an_edge(env):
    from flow_fixtures import example_data
    ok = gate_run(env, env.candidate("flow", "f_one", example_data()))
    assert ok.status == "passed" and checks(ok) == {"validate": True, "walk": True, "locks": True}
    bad = gate_run(env, env.candidate("flow", "f_two", BODY))  # does not load as a flow
    assert bad.status == "failed" and checks(bad)["walk"] is False
    doc = example_data()
    doc["steps"]["orphan"] = {**doc["steps"]["lost_card"], "on": {"timeout": "bye", "max_turns": "bye"}}  # no path reaches it
    g = gate_run(env, env.candidate("flow", "f_three", doc))
    assert g.status == "failed" and checks(g)["walk"] is False


def test_run_gate_composes_an_agent_and_fails_one_the_composer_refuses(env):
    from test_studio_agent import body as agent_body
    ok = gate_run(env, env.candidate("agent", "a_one", agent_body(name="a_one")))
    assert ok.status == "passed" and checks(ok) == {"validate": True, "frozen": True, "locks": True}
    bad = gate_run(env, env.candidate("agent", "a_two", {"grants": []}))
    assert bad.status == "failed" and checks(bad)["frozen"] is False


def test_run_gate_fails_on_a_stale_lock(env):
    a = env.live("agent", "a_one")
    v = env.candidate("flow", "f_one", BODY, locks={"agent:a_one": {"version": a.version, "sha256": "0" * 64}})
    assert checks(gate_run(env, v))["locks"] is False


def test_run_gate_supersede_dry_run_fails_in_use_and_flags_nothing(env):
    env.live("tool", "t_one", TOOL)
    agent = env.live("agent", "a_one", {"grants": ["t_one"]})
    env.issues["agent"] = [BlockIssue("guardrail_unknown", "guardrail", "x")]
    g = gate_run(env, env.candidate("tool", "t_one", {**TOOL, "title": "two"}))
    assert g.status == "failed" and checks(g)["supersede"] is False
    env.issues["agent"] = [BlockIssue("entry_tier_below_grants", "entry_tier", "x")]  # a regate case: passes, writes nothing
    g = gate_run(env, env.candidate("tool", "t_one", {**TOOL, "title": "three"}))
    assert g.status == "passed" and checks(g)["supersede"] is True
    assert env.store.active_version("agent", "a_one").regate is False
    assert [t.op for t in env.store.transitions("agent", "a_one")] == ["submit", "gate", "promote_test", "approve", "activate"]
    assert agent.regate is False


def test_a_gate_goes_stale_when_the_active_set_hash_changes(env):
    v = env.candidate()
    gate_run(env, v)
    env.active = replace(env.active, packs_sha256="0" * 64)
    refused("gate_stale", lambda: env.s.promote_test(v.kind, v.name, v.version, sha=v.sha256, subject=ALICE))
    assert gate_run(env, v).status == "passed"  # a new run against the new set
    env.s.promote_test(v.kind, v.name, v.version, sha=v.sha256, subject=ALICE)


def test_promote_test_needs_a_passed_gate_and_the_matching_sha(env):
    v = env.candidate()
    pt = lambda sha=v.sha256: env.s.promote_test(v.kind, v.name, v.version, sha=sha, subject=ALICE)  # noqa: E731
    refused("gate_missing", pt)
    env.gate(v, "failed")
    refused("gate_failed", pt)
    env.gate(v)
    refused("hash", lambda: pt("0" * 64))
    assert env.store.test_pointer(v.kind, v.name) is None
    pt()
    t = env.store.test_pointer(v.kind, v.name)
    assert (t.version, t.sha256, t.promoted_by) == (v.version, v.sha256, "alice")
    assert [(e.action, e.kind, e.reason) for e in env.chain.events[-2:]] == [
        ("studio.promote_test", "attempt", "allowed"), ("studio.promote_test", "outcome", "promoted to test")]


def test_promote_test_refuses_a_version_that_is_not_a_candidate(env):
    v = env.live()
    refused("state", lambda: env.s.promote_test(v.kind, v.name, v.version, sha=v.sha256, subject=ALICE))


def test_live_needs_the_current_test_pointer_and_the_sha(env):
    v1 = env.ready(env.candidate())
    env.store.put_draft("template", "t_one", {"title": "two"}, expected_rev=1, actor="alice")
    v2 = env.ready(env.candidate())  # the test pointer moved on to v002
    refused("not_in_test", act(env, v1))
    assert env.chain.events[-1].reason == "not in test"
    refused("hash", lambda: env.s.activate(v2.kind, v2.name, v2.version, sha="0" * 64, subject=ALICE))
    assert go_live(env, v2).state == "active"


def test_one_user_does_every_step(env):
    d = env.store.create_draft("guardrail", "g_one", {"screen": "strict"}, actor="alice")
    v = env.s.submit("guardrail", "g_one", expected_rev=d.rev, subject=ALICE)
    assert gate_run(env, v).status == "passed"
    env.s.promote_test(v.kind, v.name, v.version, sha=v.sha256, subject=ALICE)
    assert go_live(env, v).state == "active"
    env.s.disable(v.kind, v.name, v.version, sha=v.sha256, reason_code="incident", subject=ALICE)
    assert {t.actor for t in env.store.transitions(v.kind, v.name)} == {"alice"}


@pytest.mark.parametrize("op", ["retire", "disable"])
def test_retire_and_disable_check_the_sha(env, op):
    v = env.live()
    refused("hash", lambda: getattr(env.s, op)(v.kind, v.name, v.version, sha="0" * 64, reason_code="x", subject=ALICE))
    after = env.store.get_version(v.kind, v.name, v.version)
    assert (after.state, after.disabled) == ("active", False)


def test_rollback_without_a_draft_creates_it_and_records_where_it_came_from(env):
    _two_versions(env)
    d = env.store.get_draft("template", "t_one")
    env.store.delete_draft("template", "t_one", expected_rev=d.rev, actor="alice")
    v = env.s.rollback_candidate("template", "t_one", "v001", subject=BOB)
    assert (v.version, v.state, v.body) == ("v003", "candidate", BODY)
    assert env.store.get_draft("template", "t_one").body == BODY
    t = env.store.transitions("template", "t_one")[-1]
    assert (t.version, t.from_state, t.to_state, t.op, t.reason, t.actor) == (
        "v003", None, "candidate", "rollback", "rollback from v001", "bob")
    assert [(e.action, e.kind, e.reason) for e in env.chain.events[-2:]] == [
        ("studio.rollback", "attempt", "allowed"), ("studio.rollback", "outcome", "rolled back")]
    assert env.store.active_version("template", "t_one").version == "v002"
    gate_run(env, v, BOB)
    env.s.promote_test(v.kind, v.name, v.version, sha=v.sha256, subject=BOB)
    assert go_live(env, v, BOB).state == "active"


@pytest.mark.parametrize("keep_draft", [True, False])
def test_a_refused_rollback_leaves_the_draft_as_it_was(env, keep_draft):
    _two_versions(env)
    d = env.store.get_draft("template", "t_one")
    if not keep_draft:
        env.store.delete_draft("template", "t_one", expected_rev=d.rev, actor="alice")
    env.issues["template"] = [BlockIssue("bad", "title", "no")]  # the old body no longer validates
    refused("invalid", lambda: env.s.rollback_candidate("template", "t_one", "v001", subject=ALICE))
    assert env.store.get_draft("template", "t_one") == (d if keep_draft else None)
    assert len(env.store.list_versions("template", "t_one", after=None, limit=10).items) == 2


def test_audit_down_changes_nothing_for_gate_promote_and_rollback(env):
    _two_versions(env)
    v = env.candidate()
    env.chain.down = True
    with pytest.raises(StudioUnavailable):
        gate_run(env, v)
    assert env.store.get_gate(v.kind, v.name, v.version) is None
    env.chain.down = False
    env.gate(v)
    env.chain.down = True
    with pytest.raises(StudioUnavailable):
        env.s.promote_test(v.kind, v.name, v.version, sha=v.sha256, subject=ALICE)
    assert env.store.test_pointer(v.kind, v.name).version == "v002"
    d = env.store.get_draft("template", "t_one")
    with pytest.raises(StudioUnavailable):
        env.s.rollback_candidate("template", "t_one", "v001", subject=ALICE)
    assert env.store.get_draft("template", "t_one") == d
    assert len(env.store.list_versions("template", "t_one", after=None, limit=10).items) == 3
    live = env.store.active_version("template", "t_one")
    for fn in (lambda: env.s.retire(live.kind, live.name, live.version, sha=live.sha256, reason_code="x", subject=ALICE),
               lambda: env.s.disable(live.kind, live.name, live.version, sha=live.sha256, reason_code="x", subject=ALICE)):
        with pytest.raises(StudioUnavailable):
            fn()
    assert env.store.active_version("template", "t_one") == live


# -- owner rulings 2026-11-29 (ADR 0156 amended): flows need one admin, a rollback needs a step-up only, reject by a second admin

FLOW_BODY = {"title": "one", "start": "s1", "steps": []}


def test_a_new_flow_goes_live_with_one_admin_and_no_approval(env):
    v = env.ready(env.candidate("flow", "f_one", FLOW_BODY, locks={}))
    assert env.s.approval(v, "alice") == {"needed": False, "ok": True, "missing": [], "mine": True}
    assert act(env, v, ALICE)().state == "active" and env.store.approvals(v.kind, v.name, v.version) == []


def test_a_flow_edit_and_a_flow_after_a_disable_need_one_admin_but_an_agent_after_a_disable_still_needs_two(env):
    env.store.create_draft("flow", "f_one", FLOW_BODY, actor="alice")
    first = env.ready(env.s.submit("flow", "f_one", expected_rev=1, locks={}, subject=ALICE))
    act(env, first)()
    env.store.put_draft("flow", "f_one", FLOW_BODY | {"start": "s2"}, expected_rev=1, actor="alice")
    edit = env.ready(env.s.submit("flow", "f_one", expected_rev=2, locks={}, subject=ALICE))
    assert act(env, edit)().state == "active"  # a step edit
    env.s.disable("flow", "f_one", edit.version, sha=edit.sha256, reason_code="incident", subject=ALICE)
    env.store.put_draft("flow", "f_one", FLOW_BODY | {"title": "two"}, expected_rev=2, actor="alice")
    after = env.ready(env.s.submit("flow", "f_one", expected_rev=3, locks={}, subject=ALICE))
    assert env.s.approval(after, "alice")["needed"] is False and act(env, after)().state == "active"
    a = env.live("agent", "a_one", {"grants": []})
    env.s.disable("agent", "a_one", a.version, sha=a.sha256, reason_code="incident", subject=ALICE)
    v = env.ready(env.candidate("agent", "a_one", {"grants": [], "title": "x"}))
    assert refused("approval", act(env, v)).missing == ("second_approver",)


def test_a_rollback_to_the_replaced_version_needs_no_second_person(env):
    env.live("guardrail", "g_one", {"screen": "strict"})
    env.store.put_draft("guardrail", "g_one", {"screen": "standard"}, expected_rev=1, actor="alice")
    loose = env.ready(env.candidate("guardrail", "g_one", {"screen": "standard"}))
    assert refused("approval", act(env, loose)).missing == ("second_approver",)  # loosening needs a second person
    go_live(env, loose)
    back = env.ready(env.s.rollback_candidate("guardrail", "g_one", "v001", subject=ALICE))
    assert env.s.approval(back, "alice")["needed"] is False
    assert env.s.approval(back, "alice")["ok"] and env.store.approvals("guardrail", "g_one", back.version) == []


def test_a_rollback_to_a_version_that_was_retired_not_replaced_still_needs_a_second_person(env):
    old = env.live("agent", "a_one", {"grants": []})
    env.s.retire("agent", "a_one", old.version, sha=old.sha256, reason_code="old", subject=ALICE)
    back = env.ready(env.s.rollback_candidate("agent", "a_one", old.version, subject=ALICE))
    assert refused("approval", act(env, back)).missing == ("second_approver",)


def test_a_forged_rollback_row_with_another_body_is_not_a_rollback(env):
    env.live("agent", "a_one", {"grants": []})
    env.store.put_draft("agent", "a_one", {"grants": ["x"]}, expected_rev=1, actor="alice")
    go_live(env, env.ready(env.candidate("agent", "a_one", {"grants": ["x"]})))
    back = env.s.rollback_candidate("agent", "a_one", "v001", subject=ALICE)
    assert env.s._is_rollback(back)
    forged = env.store.add_version("agent", "a_one", {"grants": ["y"]}, parent=None, locks=None, compiled_sha256=None,
                                   actor="alice", editors=("alice",))
    env.store.add_transition("agent", "a_one", forged.version, None, "candidate", "rollback", "alice", "rollback from v001")
    assert not env.s._is_rollback(forged)


def test_a_second_admin_rejects_a_candidate_with_a_masked_one_line_note(env):
    v = env.ready(env.candidate("agent", "a_one"))
    out = env.s.reject(v.kind, v.name, v.version, reason_code="wording", note="too loose\ncard 4111 1111 1111 1111", subject=BOB)
    t = [t for t in env.store.transitions("agent", "a_one") if t.op == "reject"][-1]
    assert out.state == "rejected" and t.actor == "bob" and t.reason.startswith("wording: too loose card")
    assert "4111 1111 1111 1111" not in t.reason and "\n" not in t.reason
    rows = env.store.approvals(v.kind, v.name, v.version)
    assert [(r.approver, r.decision) for r in rows] == [("bob", "reject")]
    assert env.s.approval(v, "alice")["missing"] == ["rejected"]
    refused("state", act(env, v))


# -- owner ruling 2026-11-29 (ADR 0156 amendment): the shipped table is single-person; automated gates protect a publish --

def _shipped(monkeypatch):
    from synapse.studio import lifecycle
    monkeypatch.setattr(lifecycle, "RISK_TABLE_PATH", lifecycle.Path(lifecycle.__file__).with_name("risk_table.json"))


@pytest.mark.parametrize("kind,name", [("agent", "a_one"), ("guardrail", "g_one"), ("tool", "t_one"), ("policy", "p_one")])
def test_with_the_shipped_table_one_designer_publishes_any_type_with_no_second_person(env, monkeypatch, kind, name):
    _shipped(monkeypatch)
    v = env.ready(env.candidate(kind, name))
    assert env.s.approval(v, "alice")["needed"] is False
    assert act(env, v, ALICE)().state == "active" and env.store.approvals(v.kind, v.name, v.version) == []


def test_a_failed_gate_blocks_going_live_even_with_the_shipped_single_person_table(env, monkeypatch):
    _shipped(monkeypatch)
    v = env.candidate("agent", "a_one")
    refused("gate_missing", act(env, v))  # no gate run yet
    env.gate(v, "failed")
    refused("gate_failed", act(env, v))
    assert env.store.get_version(v.kind, v.name, v.version).state == "candidate"
