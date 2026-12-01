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


@pytest.mark.parametrize("line", ["I can't share a PIN. There's no one on the team free right now.",
                                  "For your PIN, there is no one free", "Which one is your PIN card?"])
def test_the_pronoun_one_stays_readable_on_a_line_that_names_a_secret(line):
    """'no one', 'which one': the word on its own after a determiner is not a number (the safety demo read 'no [number withheld]')."""
    assert mask_display(line) == line


def test_the_pronoun_one_stays_readable_while_a_cue_is_live():
    from synapse.guard import cue_state
    cue_state.end("c" * 32)
    mask_display("Please say your PIN.", "c" * 32)  # the cue opens for this call
    assert mask_display("There's no one on the team free right now.", "c" * 32) == "There's no one on the team free right now."


@pytest.mark.parametrize("line", ["my PIN is no one two three four", "PIN: no, one two three four", "my pin is one"])
def test_a_one_that_is_part_of_a_number_is_still_withheld(line):
    out = mask_display(line)
    assert "two" not in out and "[number withheld]" in out and not out.lower().endswith(" one")
