"""One policy hash names the table that decided, and it covers the code the rules run."""
from synapse.policy import rules
from synapse.policy.service import Decider


def test_decider_rows_carry_the_code_inclusive_production_hash():
    d = Decider("callstate", chain=None, strict_identity=True)
    got = d.decide_static({"state": {"peer": "console"}}, "staff.calls_list")
    assert got.policy_sha256 == rules.policy_sha256() == d.sha
