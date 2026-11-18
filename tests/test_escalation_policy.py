"""The escalation rows P40 to P4C: the allow and deny cases are in tests/policy_cases.py and run in test_policy_rules.py."""
from synapse.policy.rules import ACTIONS, RULES
from tests.policy_cases import CASES


def test_every_escalation_row_exists_and_has_cases():
    ids = {"P40", "P41", "P42", "P43", "P44", "P45", "P46", "P47", "P48", "P49", "P4A", "P4B", "P4C", "P4E", "P-ESC-SYS"}
    assert ids <= {r.id for r in RULES}
    for i in ids:
        assert {c.allow for c in CASES if c.rule_id == i} == {True, False}, i


def test_flags():
    assert not ACTIONS["presence.heartbeat"].audit_allow and not ACTIONS["presence.heartbeat"].state_changing
    for a in ("escalation.raise", "escalation.cancel", "presence.set", "escalation.accept", "escalation.decline", "call.flag", "routing.edit", "escalation.media"):
        assert ACTIONS[a].state_changing, a
    for a in ("escalation.read", "queue.read", "call.facts", "routing.read"):
        assert not ACTIONS[a].state_changing, a
