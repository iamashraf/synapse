"""Masking audit gaps 1-3 and 8: a DOB without a 4-digit year, a PIN split across words or turns, a bare CVV."""
import pytest

from synapse.guard import mask_display, redact_keypad

DOBS = ["14 March 88", "14th March '88", "born 3 June 90", "the fourteenth of March eighty eight",
        "3/14", "14/3", "14 March 1988", "March 14th 88"]
READABLE = ["press 1", "I have 2 accounts", "my 3 cards", "it is 12:30", "I will march on Monday", "may I ask", "1/2 a day",
            "yes", "the first one", "I lost my card in March", "on 13 November at 11", "code 12", "the code is one of three", "one two three", "the 2nd card", "call me at 12:30 on 1 line"]


@pytest.mark.parametrize("said", DOBS)
def test_dob_day_and_month_are_withheld(said):
    for fn in (redact_keypad, mask_display):
        out = fn("my date of birth is " + said)
        assert "[number withheld]" in out and not any(w in out.lower() for w in ("march", "june", "fourteen", "14", "3/", "88"))


@pytest.mark.parametrize("said", ["4 8", "2 1", "48", "twenty 1", "123", "7.", "4, 8"])
def test_a_final_line_of_only_numbers_is_withheld(said):
    assert redact_keypad(said) == "[number withheld]" == mask_display(said)


@pytest.mark.parametrize("said", ["the code is 482", "the three digits on the back are 123", "code one two three",
                                  "the digits on the back are four five six"])
def test_code_and_digits_on_the_back_cue_a_short_number(said):
    out = mask_display(said)
    assert "[number withheld]" in out and not any(c.isdigit() for c in out) and "four five six" not in out and "one two three" not in out


@pytest.mark.parametrize("said", READABLE)
def test_ordinary_speech_stays_readable(said):
    assert redact_keypad(said) == said and mask_display(said) == said
