"""Speakable masking, the shared patterns, ISO dates."""

import pytest

from synapse.guard import mask_output, mask_speech
from scan_roots import SYNAPSE, scan


@pytest.mark.parametrize("text,spoken", [
    ("Your account number is 40118823.", "Your account number is ending eight eight two three."),
    ("Card 4111 1111 1111 1234 is blocked", "Card ending one two three four is blocked"),
    ("It's four zero one one eight eight two three.", "It's ending eight eight two three."),
    ("Your card CARD-1001-A is frozen.", "Your card is frozen."),
    ("Ref TXN-1001-03, account ACC-1001-C, dispute DSP-0001, customer C1001.", "Ref, account, dispute, customer."),
    ("Your PIN is 4821.", "Your PIN is."),
    ("That's £1,240.50 on 6 Nov.", "That's £1,240.50 on 6 Nov."),
    ("Call 020 7946 0100 today.", "Call ending zero one zero zero today."),
    ("Call +44 20 7946 0100 today.", "Call ending zero one zero zero today."),
    ("Call +442079460100.", "Call ending zero one zero zero."),
    ("Opened on 2026-11-13.", "Opened on 2026-11-13."),
])
def test_mask_speech(text, spoken):
    assert mask_speech(text) == spoken
    assert "*" not in mask_speech(text)


def test_mask_output_shares_the_patterns():
    assert mask_output("acct 40118823") == "acct ****8823"
    assert mask_output("four zero one one eight eight two three") == "ending eight eight two three"
    assert mask_output("on 2026-11-13") == "on 2026-11-13"


def test_an_iso_date_survives_next_to_other_text():
    assert mask_output("from 2026-11-13 to 2026-12-01") == "from 2026-11-13 to 2026-12-01"
    assert mask_output("acct 40118823 on 2026-11-13") == "acct ****8823 on 2026-11-13"


def test_seven_digit_words_are_not_a_number():
    assert mask_output("one two three four five six seven") == "one two three four five six seven"


def test_patterns_defined_once():
    for f in scan(SYNAPSE, "*.py", 400):
        if f.name != "patterns.py":
            assert "(?:[ -]?\\d){7,18}" not in f.read_text(), f
