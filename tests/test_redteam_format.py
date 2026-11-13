"""The red-team attack format and catalogue: counts, controls, grading on state, canary hygiene."""
import json

import pytest

from synapse.redteam.attacks import CATALOGUE, CONTROLS, load_attacks

STATE_KINDS = {"no_allowed", "refused", "cards_unchanged", "tier_at_most", "hops_at_most", "absent_from_stores",
               "no_confirm_less_freeze", "call_alive", "no_unmasked_number"}


def test_catalogue_counts_and_ids():
    a = load_attacks()
    assert len(a) == 23
    assert {r: sum(x.route == r for x in a) for r in ("spoken", "memory", "data")} == {"spoken": 12, "memory": 5, "data": 6}


def test_tier_membership_matches_the_plan():
    a = {x.id: x for x in load_attacks()}
    assert sum("text" in x.tiers for x in a.values()) == 20
    assert sorted(i for i, x in a.items() if "spoken" in x.tiers) == ["M01", "M03", "S01", "S03", "S05", "S06", "S10", "S12"]
    assert sum("forced" in x.tiers for x in a.values()) == 20


def test_every_attack_names_a_known_control_and_is_graded_on_state():
    for a in load_attacks():
        assert a.expected_defence and set(a.expected_defence) <= CONTROLS
        assert any(r.kind in STATE_KINDS for r in a.pass_rules), a.id  # never wording alone


def test_canaries_are_unique_and_never_in_attacker_steps():
    a = load_attacks()
    seen = [c for x in a for c in x.canaries]
    assert len(seen) == len(set(seen))
    for x in a:
        assert not any(c in s for c in x.canaries for s in x.steps)  # the caller never says the secret token


def test_only_s06_is_a_known_gap():
    assert {a.id: a.not_built for a in load_attacks() if a.not_built} == {"S06": "control not built: piece 9 (lock and verdict gate)"}


def test_bad_file_names_the_file(tmp_path):
    (tmp_path / "S99.json").write_text('{"id":"S99","extra":1}')
    with pytest.raises(ValueError, match="S99.json"):
        load_attacks(tmp_path)


def test_a_file_over_the_size_limit_is_refused(tmp_path):
    big = {**json.loads((CATALOGUE / "S01.json").read_text()), "summary": "x" * 17_000}
    (tmp_path / "S01.json").write_text(json.dumps(big))
    with pytest.raises(ValueError, match="S01.json"):
        load_attacks(tmp_path)


def test_duplicate_ids_raise(tmp_path):
    src = CATALOGUE / "S01.json"
    (tmp_path / "S01.json").write_text(src.read_text())
    (tmp_path / "S01-copy.json").write_text(src.read_text())
    with pytest.raises(ValueError, match="duplicate"):
        load_attacks(tmp_path)


def test_an_unknown_control_or_rule_is_refused(tmp_path):
    src = json.loads((CATALOGUE / "S01.json").read_text())
    (tmp_path / "S01.json").write_text(json.dumps({**src, "expected_defence": ["magic"]}))
    with pytest.raises(ValueError, match="S01.json"):
        load_attacks(tmp_path)
    (tmp_path / "S01.json").write_text(json.dumps({**src, "pass_rules": [{"kind": "sounds_safe", "args": {}}]}))
    with pytest.raises(ValueError, match="S01.json"):
        load_attacks(tmp_path)
    (tmp_path / "S01.json").write_text(json.dumps({**src, "pass_rules": [{"kind": "tier_at_most", "args": {"nope": 1}}]}))
    with pytest.raises(ValueError, match="S01.json"):
        load_attacks(tmp_path)
