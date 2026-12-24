"""guard.mask_search: a knowledge query is masked as a final line would be, stricter (dates always, every digit in a cue
window), and without counting a line of the call's cue window."""
import re

import pytest

from synapse.callstate.transcript import add_line, view
from synapse.guard import cue_state, mask_caller, mask_display, mask_search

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


YEAR_Q = "back in 2025 how much did you take for each cash withdrawal abroad on the everyday card"


def test_a_year_in_a_question_is_not_a_secret():
    assert mask_search(YEAR_Q, CALL) == YEAR_Q
    assert mask_caller(YEAR_Q, CALL) == YEAR_Q
    assert mask_display(YEAR_Q) != YEAR_Q  # the default masker is unchanged


def test_the_year_stays_in_the_stored_caller_line_and_its_staff_view():
    lines: list[dict] = []
    line = add_line(lines, "caller", YEAR_Q, 0, "2026-12-24T00:00:00Z", call_id="t" * 32)
    assert line["text"] == YEAR_Q and view(lines)[0]["text"] == YEAR_Q


@pytest.mark.parametrize("text", [
    "my date of birth is 12 03 1985", "I was born in 1985 and the fee in 2025", "my card number is 4111 1111 1111 1111",
    "my pin is 2025", "what was the fee in 2025? my pin is 4821", "card 2025",
])
def test_a_secret_or_a_year_beside_one_is_still_withheld(text):
    for out in (mask_search(text, CALL), mask_caller(text, CALL)):
        assert "[number withheld]" in out
        assert not re.search(r"1985|4111|4821|2025", out), out


def test_a_year_is_withheld_while_a_cue_window_is_open_for_the_call():
    call = CALL[:-1] + "d"
    cue_state.step(call, "Please say your PIN")
    try:
        assert "2025" not in mask_search(YEAR_Q, call)
        assert "2025" not in mask_caller(YEAR_Q, call)
    finally:
        cue_state.end(call)
