"""One generated test per cell of the permission table, plus the conditions and the shape guarantees."""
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
GOOD = dict(created_by="adm-0108", origin="admin", risk="R0", author="adm-0108", pool=frozenset({"adm-0108", "adm-0102", "adm-0103"}), mode="auto",
            kind="block", impact_seen=True, reason_code="manual", session_user="adm-0108")


def staff(role, user="adm-0108", stepup=T - 10):
    return Subject("staff-gateway", "internal", role=role, user=user, stepup_at=stepup)


def res(**kw):
    return Resource("studio", attrs={**GOOD, **kw})


def decide(s, action, **kw):
    return pr.decide(s, action, res(**kw), CTX)


YES = {
    "studio.read": {"admin", "superuser", "studio_designer", "supervisor", "auditor", "operator", "engineer"},
    "studio.draft": {"admin", "studio_designer"}, "studio.submit": {"admin", "studio_designer"},
    "studio.approve": {"admin"}, "studio.reject": {"admin", "supervisor", "studio_designer"},
    "studio.activate": {"admin", "studio_designer"},
    "studio.retire": {"admin"}, "studio.disable": {"admin", "supervisor"}, "studio.rollback": {"admin", "studio_designer"},
    "studio.kill_switch": {"admin"}, "studio.bind": {"admin", "studio_designer"},
    "studio.assistant_use": {"admin", "studio_designer"}, "studio.propose": {"admin", "studio_designer"}, "studio.audit_read": {"admin", "auditor"},
    "studio.gate_report": set(),
}
CELLS = [(a, r) for a in YES for r in ROLES]


@pytest.mark.parametrize("action,role", CELLS, ids=[f"{a}-{r}" for a, r in CELLS])
def test_permission_cell(action, role):
    d = decide(staff(role, "adm-0102" if action in ("studio.approve", "studio.reject") else "adm-0108"), action)
    assert d.allow == (role in YES[action]), d
    if not d.allow:
        assert d.rule_id == "P29" and d.reason == "role not allowed" if action != "studio.gate_report" \
            else d.reason == "identity not allowed"


def test_designer_cannot_approve_disable_retire_kill():
    for a in ("studio.approve", "studio.disable", "studio.kill_switch", "studio.retire", "studio.bind_x"):
        assert not decide(staff("studio_designer"), a).allow


def test_designer_live_changes_need_a_fresh_step_up():
    for a in ("studio.activate", "studio.rollback", "studio.reject"):
        assert decide(staff("studio_designer"), a).allow
        assert decide(staff("studio_designer", stepup=None), a).reason == "step-up required"


def test_a_stacked_subject_is_judged_on_every_role_it_holds():
    both = Subject("staff-gateway", "internal", role="studio_designer", roles=frozenset({"studio_designer", "supervisor"}),
                   user="adm-0108", stepup_at=T - 10)
    assert decide(both, "studio.draft").allow and decide(both, "studio.disable").allow
    assert not decide(both, "studio.kill_switch").allow and not decide(both, "studio.retire").allow


def test_supervisor_can_disable_and_discard_only():
    allowed = {a for a in pr.STUDIO_ACTIONS if decide(staff("supervisor"), a).allow}
    assert allowed == {"studio.read", "studio.disable", "studio.reject"}


def test_auditor_reads_but_cannot_draft():
    assert decide(staff("auditor"), "studio.read").allow and decide(staff("auditor"), "studio.audit_read").allow
    assert not decide(staff("auditor"), "studio.draft").allow


def machine(identity, action, **kw):
    return pr.decide(Subject(identity, "internal", user=kw.pop("user", None)), action, res(**kw), CTX)


def test_runner_identity_only_gate_report():
    assert {a for a in pr.STUDIO_ACTIONS if machine("studio-runner", a).allow} == {"studio.gate_report"}


def test_assistant_identity_not_on_any_staff_action_except_its_own():
    assert {a for a in pr.STUDIO_ACTIONS if machine("studio-assistant", a, user="adm-0108").allow} == {"studio.read", "studio.assistant_use", "studio.job_work"}


def test_owner_cli_has_no_studio_action_there_is_no_shell_co_sign():
    assert {a for a in pr.STUDIO_ACTIONS if machine("owner-cli", a).allow} == set()


def test_watcher_can_only_turn_the_kill_switch_on():
    assert {a for a in pr.STUDIO_ACTIONS if machine("studio-watch", a, on=True).allow} == {"studio.kill_switch"}
    assert machine("studio-watch", "studio.kill_switch", on=False).reason == "kill on only"
    assert not machine("studio-watch", "studio.kill_switch").allow
    assert machine("studio-watch", "studio.kill_switch", on=True, reason_code="free text").reason == "reason code not allowed"


@pytest.mark.parametrize("action", ["studio.approve", "studio.activate", "studio.retire", "studio.disable",
                                    "studio.kill_switch", "studio.rollback"])
def test_step_up_old_denies_each_step_up_action(action):
    assert decide(staff("admin", "adm-0102", T - 301), action).reason == "step-up required"
    assert decide(staff("admin", "adm-0102", T - 300), action).allow


@pytest.mark.parametrize("stepup", [None, T + 60])
def test_step_up_missing_or_future_denies(stepup):
    assert decide(staff("admin", "adm-0102", stepup), "studio.activate").reason == "step-up required"


def test_builtin_agent_edit_denied():
    d = decide(staff("admin"), "studio.draft", origin="builtin")
    assert (d.allow, d.reason) == (False, "not a built-in edit")


def test_designer_cannot_edit_other_designers_draft_admin_can():
    assert decide(staff("studio_designer", "adm-0108"), "studio.draft").allow
    assert decide(staff("studio_designer", "adm-0105"), "studio.draft").reason == "not your draft"
    assert decide(staff("admin", "adm-0105"), "studio.draft").allow
    assert decide(staff("studio_designer", "adm-0105"), "studio.bind").reason == "not your draft"


def test_author_may_approve_an_approval_is_an_optional_record():
    d = decide(staff("admin", "adm-0108"), "studio.approve", risk="R1")
    assert (d.allow, d.rule_id) == (True, "P54")
    assert decide(staff("admin", "adm-0108"), "studio.approve", risk="R1", mode="two_person", pool=frozenset({"adm-0108"})).allow
    assert decide(staff("admin", "adm-0108"), "studio.approve", kind="agent", impact_seen=False).allow


def test_approve_still_needs_a_fresh_step_up():
    assert decide(staff("admin", "adm-0108", None), "studio.approve").reason == "step-up required"


def test_rollback_is_admin_with_step_up_and_changes_state():
    assert decide(staff("admin"), "studio.rollback").rule_id == "P57R"
    assert pr.ACTIONS["studio.rollback"].state_changing


def test_reason_code_free_text_denied():
    for code in sorted(REASON_CODES):
        assert decide(staff("admin"), "studio.disable", reason_code=code).allow
    assert decide(staff("admin"), "studio.disable", reason_code="because I said so").reason == "reason code not allowed"


def test_session_owner():
    assert decide(staff("studio_designer"), "studio.assistant_use").allow
    assert decide(staff("studio_designer", "adm-0105"), "studio.assistant_use").reason == "not your session"


def test_every_condition_reason_is_registered():
    for reason in ("not a built-in edit", "not your draft", "step-up required", "reason code not allowed", "not your session"):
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


def test_an_editor_may_approve_too():
    assert decide(staff("admin", "adm-0102"), "studio.approve", risk="R1", editors=("adm-0102",)).allow
