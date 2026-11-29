import pytest

from synapse.studio.approval import APPROVAL_MODE_KEY, ApprovalRow, mode_from_env, required_signers, satisfied

SHA, GATE, NOW = "a" * 64, "b" * 64, 10_000.0
OWNER = "user"


def row(who, channel="browser", decision="approve", stepup=NOW - 10, sha=SHA, gate=GATE):
    return ApprovalRow(who, channel, decision, NOW - 5, None if channel == "shell" else stepup, sha, gate)


def judge(rule, rows, **kw):
    return satisfied(rule, rows, author="alice", owner_os_user=OWNER, version_sha=SHA, gate_sha=GATE, now=NOW, **kw)


def test_r0_author_with_stepup_satisfies():
    assert judge(required_signers("R0", "alice", frozenset(), "auto"), [row("alice")]).ok


def test_r0_without_fresh_stepup_missing():
    r = judge(required_signers("R0", "alice", frozenset(), "auto"), [row("alice", stepup=NOW - 306)])  # 301 s before it was given
    assert not r.ok and "fresh_stepup" in r.missing


def test_r1_auto_pool_empty_needs_author_browser_and_owner_shell():
    rule = required_signers("R1", "alice", frozenset(), "auto")
    assert judge(rule, [row("alice"), row(OWNER, "shell")]).ok


def test_r1_auto_pool_empty_browser_only_missing_shell_cosign():
    r = judge(required_signers("R1", "alice", frozenset(), "auto"), [row("alice")])
    assert not r.ok and r.missing == ("shell_cosign",)


def test_r1_auto_shell_by_non_owner_ignored():
    r = judge(required_signers("R1", "alice", frozenset(), "auto"), [row("alice"), row("mallory", "shell")])
    assert not r.ok and "shell_cosign" in r.missing


def test_r1_auto_pool_nonempty_author_approval_does_not_count():
    r = judge(required_signers("R1", "alice", frozenset({"bob"}), "auto"), [row("alice")])
    assert not r.ok and "self_approval" in r.missing


def test_r1_auto_pool_nonempty_other_user_satisfies():
    assert judge(required_signers("R1", "alice", frozenset({"bob"}), "auto"), [row("bob")]).ok


def test_r1_auto_pool_nonempty_shell_not_required():
    rule = required_signers("R1", "alice", frozenset({"bob"}), "auto")
    assert ("shell", "owner") not in rule.needs and judge(rule, [row("bob")]).ok


def test_single_signer_mode_ignores_pool():
    rule = required_signers("R1", "alice", frozenset({"bob"}), "single_signer")
    assert not judge(rule, [row("bob")]).ok
    assert judge(rule, [row("alice"), row(OWNER, "shell")]).ok


def test_two_person_needs_two_distinct_non_authors():
    rule = required_signers("R1", "alice", frozenset({"bob", "carol"}), "two_person")
    assert judge(rule, [row("bob"), row("carol")]).ok
    r = judge(rule, [row("bob"), row("alice")])
    assert not r.ok and "self_approval" in r.missing


def test_two_person_same_user_twice_counts_once():
    r = judge(required_signers("R1", "alice", frozenset({"bob", "carol"}), "two_person"), [row("bob"), row("bob")])
    assert not r.ok and "second_signature" in r.missing


def test_two_person_pool_of_one_never_satisfiable():
    rule = required_signers("R1", "alice", frozenset({"bob"}), "two_person")
    r = judge(rule, [row("bob"), row("carol"), row("dave")])
    assert not r.ok and r.missing == ("second_approver",)


def test_two_person_r0_is_one_approval():
    assert judge(required_signers("R0", "alice", frozenset(), "two_person"), [row("alice")]).ok


def test_row_for_other_version_sha_does_not_count():
    r = judge(required_signers("R0", "alice", frozenset(), "auto"), [row("alice", sha="c" * 64)])
    assert not r.ok and "hash_mismatch" in r.missing


def test_row_for_other_gate_sha_does_not_count():
    r = judge(required_signers("R0", "alice", frozenset(), "auto"), [row("alice", gate="c" * 64)])
    assert not r.ok and "hash_mismatch" in r.missing


def test_reject_row_blocks():
    r = judge(required_signers("R0", "alice", frozenset(), "auto"), [row("alice"), row("bob", decision="reject")])
    assert not r.ok and r.missing == ("rejected",)


def test_mode_unknown_value_fails_closed():
    with pytest.raises(ValueError):
        mode_from_env({APPROVAL_MODE_KEY: "two-person"})
    with pytest.raises(ValueError):
        required_signers("R0", "alice", frozenset(), "anything")
    assert mode_from_env({}) == "second_person" and mode_from_env({APPROVAL_MODE_KEY: ""}) == "second_person"
    assert mode_from_env({APPROVAL_MODE_KEY: "two_person"}) == "two_person"


def test_second_person_low_needs_nobody_and_high_needs_one_non_author():
    assert required_signers("R0", "alice", frozenset(), "second_person").needs == ()
    rule = required_signers("R1", "alice", frozenset(), "second_person")  # no pool: "other" is judged against the authors
    assert judge(rule, []).missing == ("second_approver",)
    assert judge(rule, [row("alice")]).missing == ("self_approval",)
    assert judge(rule, [row("bob")], authors=frozenset({"bob"})).missing == ("self_approval",)  # any editor is an author
    assert judge(rule, [row(OWNER, "shell")]).missing == ("second_approver",)  # a shell cosign is not the second person
    assert judge(rule, [row("bob")]).ok


def test_freshness_is_judged_when_the_approval_was_given():
    rule = required_signers("R1", "alice", frozenset(), "second_person")
    old = ApprovalRow("bob", "browser", "approve", NOW - 3600, NOW - 3610, SHA, GATE)  # an hour ago, 10 s after a step-up
    assert judge(rule, [old]).ok
    late = ApprovalRow("bob", "browser", "approve", NOW - 3600, NOW - 3910, SHA, GATE)  # 310 s after its step-up
    assert judge(rule, [late]).missing == ("fresh_stepup",)


def test_decision_is_pure_over_rows():
    rows, rule = [row("alice"), row(OWNER, "shell")], required_signers("R1", "alice", frozenset(), "auto")
    before = list(rows)
    assert judge(rule, rows) == judge(rule, rows) and rows == before


def test_second_approver_is_configuration_only():
    rows = [row("bob"), row("carol")]
    pool = frozenset({"bob", "carol"})
    assert judge(required_signers("R1", "alice", pool, "auto"), rows).ok
    assert judge(required_signers("R1", "alice", pool, "two_person"), rows).ok
    assert not judge(required_signers("R1", "alice", pool, "two_person"), rows[:1]).ok


def test_every_editor_is_an_author_for_the_other_seat():
    rule = required_signers("R1", "alice", frozenset({"bob", "carol"}), "auto")
    r = judge(rule, [row("carol")], authors=frozenset({"carol"}))
    assert not r.ok and r.missing == ("self_approval",)
    assert judge(rule, [row("bob")], authors=frozenset({"carol"})).ok
