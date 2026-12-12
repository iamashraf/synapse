"""One policy hash names the table that decided, and it covers the code the rules run."""
from synapse.policy import rules
from synapse.policy.service import Decider


def test_decider_rows_carry_the_code_inclusive_production_hash():
    d = Decider("callstate", chain=None, strict_identity=True)
    got = d.decide_static({"state": {"peer": "console"}}, "staff.calls_list")
    assert got.policy_sha256 == rules.policy_sha256() == d.sha


def test_studio_and_production_deciders_agree_on_the_hash_of_the_same_rules():
    from synapse.studio import policy_rows, routes
    same = Decider("studio", chain=None, strict_identity=True, rules=rules.RULES, actions=rules.ACTIONS)
    assert same.sha == Decider("callstate", chain=None, strict_identity=True).sha == rules.policy_sha256()
    d = routes.studio_decider(None)
    assert d.sha == policy_rows.policy_sha256() != same.sha  # the studio rows and conditions are part of what it hashes
