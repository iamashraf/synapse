"""The engine against a small test-only table: default deny, deciding rule, ABAC, roles, time, errors."""
from dataclasses import replace
from datetime import datetime, timezone

import pytest

from synapse.policy.engine import CONDITIONS, authorize, check_rules, condition, explain, policy_sha256
from synapse.policy.model import ActionSpec, Context, Resource, Rule, Subject

NOW_UNIX = 1_800_000_000.0
CTX = Context(now=1000.0, wall=datetime.fromtimestamp(NOW_UNIX, timezone.utc), limits={"stepup_max": 300})
RES = Resource(kind="thing")
RES_OWNED = Resource(kind="thing", owner="C1", attrs={"me": "C1"})
RES_OTHER_OWNER = Resource(kind="thing", owner="C2", attrs={"me": "C1"})
SUBJ_AGENT = Subject(identity="agent", listener="internal", audience="capability", bound_call="c1")
SUBJ_MEMORY = replace(SUBJ_AGENT, identity="memory")
SUBJ_AGENT_WRONG_AUD = replace(SUBJ_AGENT, audience="memory")
SUBJ_AGENT_PUBLIC = replace(SUBJ_AGENT, listener="public")
SUP_TEAM_A = Subject(identity="staff-gateway", listener="internal", user="u1", role="supervisor", team="A", stepup_at=NOW_UNIX)
AGENT_STAFF = replace(SUP_TEAM_A, role="agent")


def call_of_team(team: str) -> Resource:
    return Resource(kind="call", team=team)


for _name, _fn in {
    "t_owner": lambda s, r, c: None if r.owner == r.attrs.get("me") else "not the owner",
    "t_team": lambda s, r, c: None if s.team == r.team else "not your team",
    "t_fresh": lambda s, r, c: None if s.stepup_at and c.wall.timestamp() - s.stepup_at <= c.limits["stepup_max"] else "step-up too old",
    "t_boom": lambda s, r, c: (_ for _ in ()).throw(RuntimeError("kaboom")),
}.items():
    if _name not in CONDITIONS:
        condition(_name)(_fn)

ROWS = (
    Rule("T-DENY", frozenset({"staff.manage"}), effect="deny"),
    Rule("T0", frozenset({"staff.manage"}), roles=frozenset({"supervisor"})),
    Rule("T1", frozenset({"bank.read"}), listeners=frozenset({"internal"}), identities=frozenset({"agent"}),
         audiences=frozenset({"capability"}), conditions=("t_owner",)),
    Rule("T2", frozenset({"call.watch"}), identities=frozenset({"staff-gateway"}), roles=frozenset({"supervisor"}),
         conditions=("t_team",)),
    Rule("T3", frozenset({"call.takeover"}), identities=frozenset({"staff-gateway"}), roles=frozenset({"supervisor"}),
         conditions=("t_team", "t_fresh")),
    Rule("T4", frozenset({"bank.boom"}), conditions=("t_boom",)),
    Rule("T-HEALTH", frozenset({"health.read"}), listeners=frozenset({"internal"}), identities=frozenset({"*"})),
)
ACT = {a: ActionSpec(False) for r in ROWS for a in r.actions}


def run(subj, action, res=RES):
    return authorize(subj, action, res, CTX, rules=ROWS, actions=ACT)


def test_default_deny_unknown_action():
    d = run(SUBJ_AGENT, "nope.nothing")
    assert (d.allow, d.rule_id, d.reason) == (False, "P29", "unknown action")


def test_allow_records_the_deciding_rule():
    d = run(SUBJ_AGENT, "bank.read", RES_OWNED)
    assert d.allow and d.rule_id == "T1" and len(d.policy_sha256) == 64


def test_first_failing_condition_is_the_reason():
    d = run(SUBJ_AGENT, "bank.read", RES_OTHER_OWNER)
    assert (d.allow, d.rule_id, d.reason) == (False, "T1", "not the owner")


def test_wrong_identity_wrong_audience_wrong_listener():
    assert run(SUBJ_MEMORY, "bank.read", RES_OWNED).reason == "identity not allowed"
    assert run(SUBJ_AGENT_WRONG_AUD, "bank.read", RES_OWNED).reason == "wrong audience"
    assert run(SUBJ_AGENT_PUBLIC, "bank.read", RES_OWNED).reason == "wrong listener"
    assert run(replace(SUBJ_AGENT, audience=None), "bank.read", RES_OWNED).reason == "wrong audience"
    assert all(not run(s, "bank.read", RES_OWNED).allow and run(s, "bank.read", RES_OWNED).rule_id == "P29"
               for s in (SUBJ_MEMORY, SUBJ_AGENT_WRONG_AUD, SUBJ_AGENT_PUBLIC))


def test_role_and_team_attributes():
    assert run(SUP_TEAM_A, "call.watch", call_of_team("A")).allow
    assert run(SUP_TEAM_A, "call.watch", call_of_team("B")).reason == "not your team"
    assert run(AGENT_STAFF, "call.watch", call_of_team("A")).reason == "role not allowed"


def test_time_attribute_step_up_freshness():
    fresh = replace(SUP_TEAM_A, stepup_at=NOW_UNIX - 100)
    stale = replace(SUP_TEAM_A, stepup_at=NOW_UNIX - 400)
    assert run(fresh, "call.takeover", call_of_team("A")).allow
    assert run(stale, "call.takeover", call_of_team("A")).reason == "step-up too old"


def test_deny_rule_beats_allow_rule():
    d = run(SUP_TEAM_A, "staff.manage")
    assert (d.allow, d.rule_id) == (False, "T-DENY")


def test_condition_that_raises_denies_and_names_no_message(caplog):
    d = run(SUBJ_AGENT, "bank.boom")
    assert (d.allow, d.rule_id, d.reason) == (False, "P-ERR", "policy error")
    assert "kaboom" not in caplog.text and "RuntimeError" in caplog.text


def test_explain_lists_every_rule_for_the_action():
    steps = explain(SUBJ_AGENT, "bank.read", RES_OTHER_OWNER, CTX, rules=ROWS, actions=ACT)
    assert [(s.rule_id, s.subject_match, s.failed) for s in steps] == [("T1", True, "not the owner")]
    two = explain(SUP_TEAM_A, "staff.manage", RES, CTX, rules=ROWS, actions=ACT)
    assert [(s.rule_id, s.subject_match) for s in two] == [("T-DENY", True), ("T0", True)]
    assert explain(SUBJ_MEMORY, "bank.read", RES_OWNED, CTX, rules=ROWS, actions=ACT)[0].failed == "identity not allowed"


def test_policy_hash_changes_with_a_rule_and_is_stable():
    a = policy_sha256(ROWS, ACT)
    assert a == policy_sha256(ROWS, ACT) and a != policy_sha256(ROWS[:-1], ACT)
    assert a != policy_sha256(ROWS, {**ACT, "bank.read": ActionSpec(True)})
    assert a != policy_sha256(ROWS, ACT, extra=b"x")


def dup_ids():
    return ROWS + (ROWS[0],), ACT


def no_actions():
    return (Rule("X", frozenset()),), ACT


def unknown_condition():
    return (Rule("X", frozenset({"bank.read"}), conditions=("nope",)),), ACT


def action_without_spec():
    return (Rule("X", frozenset({"bank.unlisted"})),), ACT


def deny_with_condition():
    return (Rule("X", frozenset({"bank.read"}), effect="deny", conditions=("t_owner",)),), ACT


@pytest.mark.parametrize("bad", [dup_ids, no_actions, unknown_condition, action_without_spec, deny_with_condition])
def test_check_rules_refuses_a_bad_table(bad):
    with pytest.raises(ValueError):
        check_rules(*bad())


def test_check_rules_accepts_the_test_table():
    check_rules(ROWS, ACT)


def test_duplicate_condition_name_raises():
    with pytest.raises(ValueError):
        condition("t_owner")(lambda s, r, c: None)


def test_star_identity_never_matches_browser():
    d = run(replace(SUBJ_AGENT, identity="browser", listener="internal"), "health.read")
    assert not d.allow
    assert run(SUBJ_AGENT, "health.read").allow
    assert not run(replace(SUBJ_AGENT, identity=None), "health.read").allow


def test_a_deny_rule_decides_for_the_subject_it_names_and_only_that_one():
    rows = (Rule("D", frozenset({"x.y"}), roles=frozenset({"agent"}), effect="deny"),
            Rule("A", frozenset({"x.y"})))  # the allow row matches everyone and comes after the deny
    act = {"x.y": ActionSpec(False)}
    denied = authorize(AGENT_STAFF, "x.y", RES, CTX, rules=rows, actions=act)
    assert (denied.allow, denied.rule_id, denied.reason) == (False, "D", "denied by rule")
    assert authorize(SUP_TEAM_A, "x.y", RES, CTX, rules=rows, actions=act).allow is True
    assert authorize(AGENT_STAFF, "x.y", RES, CTX, rules=rows[:1], actions=act).rule_id == "D"  # alone, it still names itself
