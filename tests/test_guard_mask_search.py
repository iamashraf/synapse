"""guard.mask_search: a knowledge query is masked as a final line would be, stricter (dates always, every digit in a cue
window), and without counting a line of the call's cue window."""
import pytest

from synapse.guard import cue_state, mask_display, mask_search

CALL = "s" * 32


def test_dates_are_withheld_whatever_the_line_says():
    assert mask_search("what changed on 12 June", CALL) == "what changed on [number withheld]"
    assert "1980" not in mask_search("my date of birth is 12 June 1980 and the ISA rate", CALL)


def test_short_digits_stay_outside_a_cue_window_and_go_inside_one():
    call = CALL[:-1] + "a"
    assert mask_search("the overdraft fee on account 482", call) == "the overdraft fee on account 482"
    cue_state.step(call, "Please say your PIN")
    try:
        assert "482" not in mask_search("the overdraft fee on account 482", call)
    finally:
        cue_state.end(call)


def test_a_query_that_names_a_cue_is_strict_and_a_plain_one_keeps_rates_and_amounts():
    assert "48" not in mask_search("my pin is 48 and what is the fee", CALL)
    assert mask_search("does the ISA pay 3.10% on £25,000", CALL) == "does the ISA pay 3.10% on £25,000"


def test_an_ordinal_inside_a_cue_window_is_withheld_whole():
    call = CALL[:-1] + "c"
    assert mask_search("it is the 5th", call) == "it is the 5th"
    cue_state.step(call, "Please say your PIN")
    try:
        assert mask_search("it is the 5th", call) == "it is the [number withheld]"
        assert mask_search("the 21st and the 3rd", call) == "the [number withheld] and the [number withheld]"
    finally:
        cue_state.end(call)


@pytest.mark.parametrize("text", ["account four eight two nought one nine", "four eight nought one nine two", "four eight nil one nine"])
def test_a_zero_said_as_nought_or_nil_joins_the_number(text):
    assert mask_search(text, CALL).count("[number withheld]") == 1 and "four" not in mask_search(text, CALL)
    assert "four" not in mask_display(text)


def test_a_query_counts_no_line_of_the_cue_window():
    call = CALL[:-1] + "b"
    cue_state.step(call, "Please say your PIN")
    try:
        before = list(cue_state.d[call])
        for _ in range(6):
            mask_search("4 8 2 1", call)
        assert cue_state.d[call] == before and cue_state.live(call)
    finally:
        cue_state.end(call)
