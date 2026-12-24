"""Speech holds a 4 to 7 digit run that an id word or a secret cue names, as the display mask does; every other figure is still spoken."""
import pytest

from synapse.guard import mask_speech
from synapse.guard.vocab import compile_vocab, default_policy
from synapse.workers.output import MaskCheck


@pytest.mark.parametrize("text, spoken", [
    ("Your policy number 4821 is active.", "Your policy number is active."),
    ("Your policy number is 4821.", "Your policy number is."),
    ("Your reference 4821 is noted.", "Your reference is noted."),
    ("Account 482193 is open.", "Account is open."),
    ("Your ref 4821.", "Your ref."),
    ("Your customer number is 90412.", "Your customer number is."),
    ("The year on the account number is 2019.", "The year on the account number is."),
])
def test_a_digit_run_after_an_id_word_is_dropped_as_a_pin_is(text, spoken):
    assert mask_speech(text) == spoken


def test_a_cue_in_the_sentence_withholds_every_digit_run_from_the_policy_minimum():
    assert mask_speech("The verification code 4821 expires soon.") == "The verification code expires soon."
    low = compile_vocab({**default_policy(), "min_digits": 3})
    assert mask_speech("The verification code 482 expires soon.", low) == "The verification code expires soon."
    assert mask_speech("The verification code 482 expires soon.") == "The verification code 482 expires soon."


def test_a_policy_cue_and_id_word_hold_in_speech():
    v = compile_vocab({**default_policy(), "cues": ["policy pin"], "id_words": [*default_policy()["id_words"], "policy"]})
    assert mask_speech("Your policy 4821 is live.", v) == "Your policy is live."
    assert mask_speech("Your policy 4821 is live.") == "Your policy 4821 is live."
    assert mask_speech("Say your policy pin 4821.", v) == "Say your policy pin."


@pytest.mark.parametrize("text", [
    "That is £50 interest free.",
    "The rate is 39.9% EAR.",
    "We are open 24 hours a day.",
    "You need 30 days notice.",
    "Press 1 for payments.",
    "Your card ending 4821 is blocked.",
    "Your account ends 4821.",
    "Your account number ending in 4821.",
    "The last 4821 is yours.",
    "Your order ORD-4821 is on its way.",
    "Your reference PN-4821 is noted.",
    "We opened in 2019 and moved in 2021.",
    "The fee rose in 2024.",
    "That is £1,240.50 on 6 Nov, or 1500 pounds in total.",
    "We open at 9am to 5pm, call back at 14:30.",
    "Opened on 2026-11-13.",
    "The limit is £5000 a day.",
    "Order 55 ships in 3 days.",
])
def test_a_figure_that_is_not_an_identifier_is_still_spoken(text):
    assert mask_speech(text) == text


def test_the_banks_published_number_is_spoken_and_a_policy_number_beside_it_is_not():
    keep = ["020 7946 0100"]
    out = MaskCheck(lambda: keep).push("Call 020 7946 0100 about policy number 4821.")[0]
    assert out == "Call 020 7946 0100 about policy number."


def test_mask_check_reads_the_calls_policy_at_check_time():
    v = compile_vocab({**default_policy(), "id_words": [*default_policy()["id_words"], "policy"]})
    assert MaskCheck(vocab=lambda: v).push("Your policy 4821.") == ["Your policy."]
    assert MaskCheck().push("Your policy 4821.") == ["Your policy 4821."]


@pytest.mark.parametrize("text", [
    "Your debit card with last four digits 1111 is now frozen.",
    "The card whose last four digits are 1111 is frozen.",
    "The last four digits of your card are 4821.",
    "Your card's last 4 digits 4821 are on file.",
])
def test_the_last_four_digits_a_caller_is_told_stay_spoken(text):
    assert mask_speech(text) == text


@pytest.mark.parametrize("text, spoken", [
    ("Your card with last four digits 12345 is frozen.", "Your card with last four digits is frozen."),
    ("The last four digits are 1234567.", "The last four digits are."),
])
def test_only_a_four_digit_run_after_the_last_four_digits_is_kept(text, spoken):
    assert mask_speech(text) == spoken


@pytest.mark.parametrize("text", ["Your PIN was changed in 2024.", "Cards issued before 2019 need a new PIN."])
def test_a_year_in_a_sentence_with_a_cue_stays_spoken(text):
    assert mask_speech(text) == text


def test_a_year_an_id_word_names_and_a_non_year_run_in_a_cued_sentence_are_dropped():
    assert mask_speech("Your PIN was changed in 4821.") == "Your PIN was changed in."
    assert mask_speech("The verification code 2024 expires soon.") == "The verification code expires soon."


@pytest.mark.parametrize("text, spoken", [
    ("Ref No. 4821 is noted.", "Ref No. is noted."),
    ("Account No. 4821 is open.", "Account No. is open."),
    ("Your ref. 4821 is noted.", "Your ref. is noted."),
    ("Your acct. 4821 is open.", "Your acct. is open."),
])
def test_an_abbreviation_full_stop_does_not_end_the_sentence(text, spoken):
    assert mask_speech(text) == spoken


@pytest.mark.parametrize("text, spoken", [
    ("Your policy number 4821, is active.", "Your policy number is active."),
    ("Your policy number, 4821, is active.", "Your policy number, is active."),
    ("Your policy number is #4821.", "Your policy number is."),
    ("Press # to continue.", "Press # to continue."),
])
def test_a_dropped_run_leaves_no_stray_comma_or_hash(text, spoken):
    assert mask_speech(text) == spoken


def test_an_extension_after_a_kept_published_number_stays_spoken():
    keep = ["020 7946 0100"]
    assert MaskCheck(lambda: keep).push("Call 020 7946 0100 extension 4412.")[0] == "Call 020 7946 0100 extension 4412."
    assert MaskCheck(lambda: keep).push("Call 020 7946 0100 about policy number 4412.")[0] == "Call 020 7946 0100 about policy number."
