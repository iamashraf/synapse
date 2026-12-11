import itertools
import socket
from dataclasses import replace

import pytest

from synapse.guard import floor, masks, profile
from synapse.guard.floor import FLOOR, Profile


def _subsets(items, max_size):
    items = sorted(items)
    return [frozenset(c) for n in range(max_size + 1) for c in itertools.combinations(items, n)]


def test_floor_is_the_loosest_allowed():
    assert FLOOR.screen == floor.SCREEN_ORDER[0]
    assert FLOOR.verdict_gate == floor.GATE_ORDER[0]
    assert FLOOR.extra_masks == frozenset() and FLOOR.blocked_topics == frozenset() and FLOOR.escalate_on == frozenset()
    assert FLOOR.refusal == "out_of_scope" and FLOOR.max_reply_sentences == floor.FLOOR_MAX_SENTENCES


def test_floor_sha_changes_with_a_constant(monkeypatch):
    before = floor.compute_sha()
    assert before == floor.FLOOR_SHA256
    monkeypatch.setattr(floor, "TOPICS", floor.TOPICS | {"x"})
    assert floor.compute_sha() != before


def test_effective_never_below_floor_exhaustive():
    n = 0
    for screen, gate, ms, ts, es, ref, sent in itertools.product(
            floor.SCREEN_ORDER, floor.GATE_ORDER, _subsets(floor.MASK_LIBRARY, 2), _subsets(floor.TOPICS, 2),
            _subsets(floor.ESCALATIONS, 2), sorted(floor.REFUSALS), range(1, 6)):
        p = Profile(screen, gate, ms, ts, ref, sent, es)
        eff = profile.effective(FLOOR, p)
        assert profile.at_least_as_strict(eff, FLOOR) and profile.at_least_as_strict(eff, p)
        if profile.at_least_as_strict(FLOOR, p):
            assert eff == replace(FLOOR, refusal=ref, max_reply_sentences=sent)  # the admin sets the cap
        n += 1
    assert n > 70000


def test_the_admin_sets_the_sentence_cap_above_the_floor():
    loose = Profile("standard", "state_changing", frozenset(), frozenset(), "out_of_scope", 5, frozenset())
    assert profile.effective(FLOOR, loose).max_reply_sentences == 5


def test_effective_unions_masks_and_topics():
    a = replace(FLOOR, extra_masks=frozenset({"email"}), blocked_topics=frozenset({"tax_advice"}))
    b = replace(FLOOR, extra_masks=frozenset({"phone"}), blocked_topics=frozenset({"legal_advice"}),
                escalate_on=frozenset({"tool_refused_twice"}))
    e = profile.effective(a, b)
    assert e.extra_masks == {"email", "phone"} and e.blocked_topics == {"tax_advice", "legal_advice"}
    assert e.escalate_on == {"tool_refused_twice"}


def test_effective_is_idempotent():
    p = Profile("strict", "every_turn", frozenset({"email"}), frozenset({"tax_advice"}), "cannot_advise", 2, frozenset({"tool_refused_twice"}))
    once = profile.effective(FLOOR, p)
    assert profile.effective(FLOOR, once) == once


def test_max_sentences_drops_after_n():
    c = profile.MaxSentencesCheck(2)
    assert [c.push(s) for s in ("A.", "B.", "C.", "D.")] == [["A."], ["B."], [], []]
    assert c.finish() == []


def test_max_sentences_state_is_per_instance():
    a, b = profile.MaxSentencesCheck(1), profile.MaxSentencesCheck(1)
    a.push("x.")
    assert a.push("y.") == [] and b.push("z.") == ["z."]


def test_extra_mask_check_masks_email_and_sort_code():
    c = profile.ExtraMaskCheck({"email", "sort_code"})
    out = c.push("Write to a.b@bank.co.uk, sort code 12-34-56.")
    assert out == ["Write to [withheld], sort code [withheld]."] and c.finish() == []


def test_unknown_mask_id_raises():
    with pytest.raises(ValueError):
        masks.apply_masks("x", ["account_number"])
    with pytest.raises(ValueError):
        profile.ExtraMaskCheck({"nope"})


def test_every_library_mask_has_a_pattern():
    assert set(masks.PATTERNS) == floor.MASK_LIBRARY


def test_no_network_needed(monkeypatch):
    monkeypatch.setattr(socket, "socket", lambda *a, **k: pytest.fail("network"))
    assert profile.effective(FLOOR, FLOOR) == FLOOR


def test_each_output_check_reports_its_rule_id_once_and_never_the_text():
    seen = []
    cap, mask = profile.MaxSentencesCheck(1, seen.append), profile.ExtraMaskCheck({"email"}, seen.append)
    topic = profile.TopicCheck({"investment_advice"}, "no.", seen.append)
    cap.push("A."), cap.push("B."), cap.push("C.")
    mask.push("fine."), mask.push("a@b.co.uk"), mask.push("c@d.co.uk")
    topic.push("Buy some stocks."), topic.push("More stocks.")
    assert seen == ["reply_capped", "reply_masked", "topic_blocked"]


def test_strict_rule_ids_are_on_the_closed_list_and_reach_the_flag_body():
    from synapse.guard import RULE_IDS
    from synapse.guard.levels import screen_at
    for text in ("see www.evil.example now", "```run```", "<b>hi</b>", "use freeze_card please"):
        reasons = screen_at(text, "strict").reasons
        assert reasons and set(reasons) <= RULE_IDS
        assert screen_at(text, "strict").kind == "other"
    assert screen_at("see www.evil.example now", "standard").reasons == []  # the standard screen does not flag it
