"""Plan 36 Task 1: one generated test per cell of the permission table, plus the conditions and the shape guarantees."""
import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

from synapse.audit.reasons import registered
from synapse.policy import rules as production
from synapse.policy.model import Context, Resource, Subject
from synapse.studio import policy_rows as pr
from synapse.studio.conditions import REASON_CODES

WALL = datetime(2026, 11, 13, 12, 0, tzinfo=timezone.utc)
T = WALL.timestamp()
CTX = Context(now=1.0, wall=WALL)
ROLES = ("admin", "studio_designer", "supervisor", "auditor", "operator", "engineer", "knowledge_reviewer", "agent")
GOOD = dict(created_by="dee", origin="admin", risk="R0", author="dee", pool=frozenset({"dee", "ann", "bob"}), mode="auto",
            kind="block", impact_seen=True, reason_code="manual", session_user="dee")


def staff(role, user="dee", stepup=T - 10):
    return Subject("staff-gateway", "internal", role=role, user=user, stepup_at=stepup)


def res(**kw):
    return Resource("studio", attrs={**GOOD, **kw})


def decide(s, action, **kw):
    return pr.decide(s, action, res(**kw), CTX)


# action -> roles that get yes (with the good attributes). Every other role must be refused.
YES = {
    "studio.read": {"admin", "studio_designer", "supervisor", "auditor", "operator", "engineer"},
    "studio.draft": {"admin", "studio_designer"}, "studio.submit": {"admin", "studio_designer"},
    "studio.approve": {"admin"}, "studio.reject": {"admin"}, "studio.activate": {"admin"},
    "studio.retire": {"admin"}, "studio.disable": {"admin", "supervisor"},
    "studio.kill_switch": {"admin"}, "studio.bind": {"admin", "studio_designer"},
    "studio.assistant_use": {"admin", "studio_designer"}, "studio.audit_read": {"admin", "auditor"},
    "studio.gate_report": set(), "studio.cosign": set(),
}
CELLS = [(a, r) for a in YES for r in ROLES]


@pytest.mark.parametrize("action,role", CELLS, ids=[f"{a}-{r}" for a, r in CELLS])
def test_permission_cell(action, role):
    d = decide(staff(role, "ann" if action in ("studio.approve", "studio.reject") else "dee"), action)
    assert d.allow == (role in YES[action]), d
    if not d.allow:
        assert d.rule_id == "P29" and d.reason == "role not allowed" if action not in ("studio.gate_report", "studio.cosign") \
            else d.reason == "identity not allowed"


def test_designer_cannot_approve_activate_disable_kill():
    for a in ("studio.approve", "studio.reject", "studio.activate", "studio.disable", "studio.kill_switch", "studio.bind_x"):
        assert not decide(staff("studio_designer"), a).allow


def test_supervisor_can_disable_only():
    allowed = {a for a in pr.STUDIO_ACTIONS if decide(staff("supervisor"), a).allow}
    assert allowed == {"studio.read", "studio.disable"}


def test_auditor_reads_but_cannot_draft():
    assert decide(staff("auditor"), "studio.read").allow and decide(staff("auditor"), "studio.audit_read").allow
    assert not decide(staff("auditor"), "studio.draft").allow


def machine(identity, action, **kw):
    return pr.decide(Subject(identity, "internal", user=kw.pop("user", None)), action, res(**kw), CTX)


def test_runner_identity_only_gate_report():
    assert {a for a in pr.STUDIO_ACTIONS if machine("studio-runner", a).allow} == {"studio.gate_report"}


def test_assistant_identity_not_on_any_staff_action_except_its_own():
    assert {a for a in pr.STUDIO_ACTIONS if machine("studio-assistant", a, user="dee").allow} == {"studio.read", "studio.assistant_use", "studio.job_work"}


def test_owner_cli_only_cosign():
    assert {a for a in pr.STUDIO_ACTIONS if machine("owner-cli", a).allow} == {"studio.cosign"}


def test_watcher_can_only_turn_the_kill_switch_on():  # the KILL record file (bundle.read_kill) is what the runtime reads
    assert {a for a in pr.STUDIO_ACTIONS if machine("studio-watch", a, on=True).allow} == {"studio.kill_switch"}
    assert machine("studio-watch", "studio.kill_switch", on=False).reason == "kill on only"
    assert not machine("studio-watch", "studio.kill_switch").allow  # no "on" fact: denied
    assert machine("studio-watch", "studio.kill_switch", on=True, reason_code="free text").reason == "reason code not allowed"


@pytest.mark.parametrize("action", ["studio.approve", "studio.activate", "studio.retire", "studio.disable",
                                    "studio.kill_switch"])
def test_step_up_old_denies_each_step_up_action(action):
    assert decide(staff("admin", "ann", T - 301), action).reason == "step-up required"
    assert decide(staff("admin", "ann", T - 300), action).allow


@pytest.mark.parametrize("stepup", [None, T + 60])
def test_step_up_missing_or_future_denies(stepup):
    assert decide(staff("admin", "ann", stepup), "studio.activate").reason == "step-up required"


def test_builtin_agent_edit_denied():
    d = decide(staff("admin"), "studio.draft", origin="builtin")
    assert (d.allow, d.reason) == (False, "not a built-in edit")


def test_designer_cannot_edit_other_designers_draft_admin_can():
    assert decide(staff("studio_designer", "dee"), "studio.draft").allow
    assert decide(staff("studio_designer", "eve"), "studio.draft").reason == "not your draft"
    assert decide(staff("admin", "eve"), "studio.draft").allow
    assert decide(staff("studio_designer", "eve"), "studio.bind").reason == "not your draft"


def test_author_cannot_approve_when_second_approver_exists_audited():
    d = decide(staff("admin", "dee"), "studio.approve", risk="R1")
    assert (d.allow, d.reason, d.rule_id) == (False, "self approval refused", "P54")  # the row id is what the audit records
    assert decide(staff("admin", "ann"), "studio.approve", risk="R1").allow


def test_author_may_approve_single_signer_path():
    d = decide(staff("admin", "dee"), "studio.approve", risk="R1", pool=frozenset({"dee"}))
    assert d.allow


def test_two_person_mode_pool_of_one_denies():
    d = decide(staff("admin", "ann"), "studio.approve", risk="R1", mode="two_person", pool=frozenset({"dee", "ann"}))
    assert (d.allow, d.reason) == (False, "second approver required")


def test_impact_seen_for_agents_only():
    assert decide(staff("admin", "ann"), "studio.approve", kind="agent", impact_seen=False).reason == "impact not seen"
    assert decide(staff("admin", "ann"), "studio.approve", kind="block", impact_seen=False).allow


def test_reason_code_free_text_denied():
    for code in sorted(REASON_CODES):
        assert decide(staff("admin"), "studio.disable", reason_code=code).allow
    assert decide(staff("admin"), "studio.disable", reason_code="because I said so").reason == "reason code not allowed"


def test_session_owner():
    assert decide(staff("studio_designer"), "studio.assistant_use").allow
    assert decide(staff("studio_designer", "eve"), "studio.assistant_use").reason == "not your session"


def test_every_condition_reason_is_registered():
    for reason in ("not a built-in edit", "not your draft", "step-up required", "self approval refused",
                   "second approver required", "impact not seen", "reason code not allowed", "not your session"):
        assert registered(reason)


def test_rules_have_distinct_ids_and_are_in_the_policy_hash():
    ids = [r.id for r in pr.RULES]
    assert len(ids) == len(set(ids)) and {r.id for r in pr.STUDIO_RULES} <= set(ids)
    assert pr.policy_sha256() != production.policy_sha256()
    assert pr.decide(staff("admin"), "studio.read", res(), CTX).policy_sha256 != production.policy_sha256()


def test_default_deny_for_unknown_studio_action():
    d = decide(staff("admin"), "studio.nuke")
    assert (d.allow, d.rule_id, d.reason) == (False, "P29", "unknown action")


def test_existing_golden_table_rows_unchanged():
    """The production table is untouched: the studio rows are an addition in policy_rows, and every old row is still there."""
    assert pr.RULES[:len(production.RULES)] == production.RULES
    assert {k: v for k, v in pr.ACTIONS.items() if k in production.ACTIONS} == production.ACTIONS
    assert not any(a.startswith("studio.") for a in production.ACTIONS)
    assert json.loads((Path(__file__).parent / "fixtures" / "policy_golden.json").read_text())


def test_an_editor_who_is_not_the_submitter_cannot_fill_the_other_seat():
    d = decide(staff("admin", "ann"), "studio.approve", risk="R1", editors=("ann",))
    assert (d.allow, d.reason) == (False, "self approval refused")
    assert decide(staff("admin", "bob"), "studio.approve", risk="R1", editors=("ann",)).allow
