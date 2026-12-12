import random
from datetime import datetime, timezone

import pytest

from synapse.policy.model import Decision
from synapse.policy.rules import ACTIONS
from synapse.studio.blocks import policy as p

SHA = "f" * 64
BANK = ["bank.list_cards", "bank.request_freeze", "bank.confirm_freeze", "bank.freeze_card", "memory.recall", "memory.save",
        "memory.forget", "knowledge.search"]
WALL = datetime(2026, 1, 15, 12, 0, tzinfo=timezone.utc)


def facts(**kw):
    d = dict(tier="voice_verified", calls_by_action={}, wall=WALL, agent="lost_card", flow="main")
    return p.NarrowFacts(**{**d, **kw})


def base(action="bank.request_freeze", allow=True):
    return Decision(allow, action, "P6" if allow else "D", "allowed" if allow else "denied by rule", SHA)


def pol(*cons, name="a", agents=(), flows=()):
    return p.PolicyDef(name=name, title="t", scope=p.PolicyScope(agents=list(agents), flows=list(flows)),
                       constraints=[p.Constraint(**c) for c in cons])


def con(kind, action="bank.request_freeze", **kw):
    return dict(kind=kind, action=action, **kw)


def test_narrow_never_grants_property():
    r = random.Random(0)
    for _ in range(5000):
        cs = []
        for _ in range(r.randint(0, 4)):
            k, a = r.choice(["min_tier", "max_calls", "deny", "window"]), r.choice(BANK)
            extra = {"min_tier": {"tier": r.choice(["unverified", "voice_verified", "strong_verified"])},
                     "max_calls": {"n": r.randint(0, 20)}, "deny": {},
                     "window": {"start": "09:00", "end": "17:30"}}[k]
            cs.append(con(k, a, **extra))
        pols = [pol(*cs)] if cs else []
        b = base(r.choice(BANK), r.random() < 0.5)
        f = facts(tier=r.choice(["unverified", "voice_verified", "strong_verified"]), calls_by_action={b.action: r.randint(0, 20)},
                  wall=datetime(2026, r.choice([1, 7]), 15, r.randint(0, 23), r.randint(0, 59), tzinfo=timezone.utc))
        out = p.narrow(b, pols, f)
        assert out.allow <= b.allow
        assert out is b or (not out.allow and out.action == b.action and out.policy_sha256 == SHA)


def test_empty_policy_list_returns_base_object():
    b = base()
    assert p.narrow(b, [], facts()) is b


def test_deny_base_is_returned_untouched():
    b = base(allow=False)
    assert p.narrow(b, [pol(con("deny"))], facts()) is b


def test_min_tier_denies_below():
    out = p.narrow(base(), [pol(con("min_tier", tier="strong_verified"))], facts())
    assert (out.allow, out.rule_id, out.reason) == (False, "PN01", "narrowed: tier too low")
    assert p.narrow(base(), [pol(con("min_tier", tier="voice_verified"))], facts()).allow


def test_max_calls_denies_at_n():
    c = pol(con("max_calls", n=2))
    assert p.narrow(base(), [c], facts(calls_by_action={"bank.request_freeze": 1})).allow
    out = p.narrow(base(), [c], facts(calls_by_action={"bank.request_freeze": 2}))
    assert (out.rule_id, out.reason) == ("PN02", "narrowed: call limit")


def test_deny_kind_denies():
    out = p.narrow(base(), [pol(con("deny"))], facts())
    assert (out.allow, out.rule_id, out.reason) == (False, "PN03", "narrowed: not permitted")


def test_window_outside_hours_denies_and_inside_allows():
    w = pol(con("window", start="09:00", end="17:00"))
    assert p.narrow(base(), [w], facts()).allow
    assert not p.narrow(base(), [w], facts(wall=datetime(2026, 1, 15, 17, 0, tzinfo=timezone.utc))).allow
    out = p.narrow(base(), [w], facts(wall=datetime(2026, 7, 15, 16, 30, tzinfo=timezone.utc)))
    assert (out.rule_id, out.reason) == ("PN04", "narrowed: outside hours")
    assert p.narrow(base(), [w], facts(wall=datetime(2026, 7, 15, 8, 30, tzinfo=timezone.utc))).allow


def test_scope_other_agent_not_applied():
    assert p.narrow(base(), [pol(con("deny"), agents=["front_door"])], facts()).allow
    assert not p.narrow(base(), [pol(con("deny"), agents=["lost_card"])], facts()).allow
    assert p.narrow(base(), [pol(con("deny"), flows=["other"])], facts()).allow


def test_first_failing_constraint_decides_in_name_order():
    a = pol(con("deny"), name="b")
    b = pol(con("min_tier", tier="strong_verified"), name="a")
    assert p.narrow(base(), [a, b], facts()).rule_id == "PN01"
    c = pol(con("max_calls", n=0), con("deny"))
    assert p.narrow(base(), [c], facts()).rule_id == "PN02"


def test_constraint_on_other_action_ignored():
    assert p.narrow(base(), [pol(con("deny", "bank.list_cards"))], facts()).allow


def codes(d):
    return {i.code for i in p.validate_policy_def(d)}


def test_unknown_action_refused():
    assert "action_unknown" in codes(pol(con("deny", "bank.wire_money")))


def test_staff_and_studio_actions_refused():
    assert "action_not_narrowable" in codes(pol(con("deny", "staff.manage")))
    assert "action_not_narrowable" in codes(pol(con("deny", "call.end")))
    assert "action_unknown" in codes(pol(con("deny", "studio.publish")))


def test_memory_and_knowledge_constraints_refused():
    """Their services decide these actions without asking call-state, so a constraint on them would never be enforced."""
    for action in ("memory.recall", "memory.save", "memory.forget", "knowledge.search"):
        assert "action_not_narrowable" in codes(pol(con("deny", action))), action
    assert codes(pol(con("deny", "bank.list_cards"))) == set()


def test_field_rules():
    assert "field_missing_for_kind" in codes(pol(con("min_tier")))
    assert "field_missing_for_kind" in codes(pol(con("max_calls")))
    assert "field_missing_for_kind" in codes(pol(con("window", start="09:00")))
    assert "field_not_for_kind" in codes(pol(con("deny", n=1)))
    assert "field_not_for_kind" in codes(pol(con("max_calls", n=1, tier="unverified")))


def test_window_bad_and_duplicate():
    for s, e in (("9:00", "17:00"), ("09:00", "24:00"), ("09:00", "09:00")):
        assert "window_bad" in codes(pol(con("window", start=s, end=e)))
    assert "duplicate_constraint" in codes(pol(con("deny"), con("deny")))
    assert codes(pol(con("deny"), con("max_calls", n=1))) == set()


def test_no_kind_can_widen():
    for kind in p.Constraint.model_fields["kind"].annotation.__args__:
        extra = {"min_tier": {"tier": "strong_verified"}, "max_calls": {"n": 0}, "deny": {}, "window": {"start": "00:00", "end": "00:01"}}[kind]
        b = base()
        out = p.narrow(b, [pol(con(kind, **extra))], facts(wall=datetime(2026, 1, 15, 12, tzinfo=timezone.utc)))
        assert out is b or (not out.allow)
        assert not out.allow


def test_narrowing_sha_stable_and_order_independent():
    a, b = pol(con("deny"), name="a"), pol(con("max_calls", n=1), name="b")
    assert p.narrowing_sha([a, b]) == p.narrowing_sha([b, a]) != p.narrowing_sha([a])
    assert len(p.narrowing_sha([])) == 64


def test_policy_sha_unchanged_by_narrowing():
    assert p.narrow(base(), [pol(con("deny"))], facts()).policy_sha256 == SHA


def test_all_narrowable_actions_exist():
    assert set(BANK) <= set(ACTIONS)


def test_reasons_registered():
    from synapse.audit.reasons import REASONS, registered

    for reason in ("narrowed: tier too low", "narrowed: call limit", "narrowed: not permitted", "narrowed: outside hours"):
        assert registered(reason) and any(t.fullmatch(reason) for t in REASONS.values())


def test_a_window_with_start_after_end_runs_overnight_and_end_equal_start_is_refused():
    w = pol(con("window", start="22:00", end="06:00"))
    assert codes(w) == set()
    at = lambda h: p.narrow(base(), [w], facts(wall=datetime(2026, 1, 15, h, 0, tzinfo=timezone.utc))).allow  # noqa: E731
    assert at(23) and at(5) and not at(6) and not at(12) and not at(21)


def test_a_window_zone_is_checked_used_and_left_out_of_the_dump_when_unset():
    from synapse.studio.blocks.common import dump
    w = pol(con("window", start="09:00", end="17:00", zone="America/New_York"))
    assert codes(w) == set()
    assert p.narrow(base(), [w], facts(wall=datetime(2026, 1, 15, 15, 0, tzinfo=timezone.utc))).allow  # 10:00 there
    assert not p.narrow(base(), [w], facts()).allow  # 07:00 there, not 12:00 London
    assert "zone_unknown" in codes(pol(con("window", start="09:00", end="17:00", zone="Mars/Base")))
    assert "field_not_for_kind" in codes(pol(con("deny", zone="UTC")))
    assert "zone" not in dump(pol(con("window", start="09:00", end="17:00")))["constraints"][0]
