"""mask_display keeps a plain money amount readable (a loan answer's "£10,000 to £25,000") and still withholds codes."""
import pytest

from synapse.guard import mask_display

W = "[number withheld]"


@pytest.mark.parametrize("text", [
    "Loans run from £10,000 to £25,000.", "£1,240.50 on 6 Nov", "borrow 1,500 pounds", "borrow 10000 pounds", "£10000", "€2,500, $3,000 or £4,000",
    "£10,000, £25,000 or £50,000 over 5 years", "rates from 4.5% and 4.5 per cent",
])
def test_plain_amounts_stay_readable(text):
    assert mask_display(text) == text


@pytest.mark.parametrize("text", [
    "4929123456789012", "4929 1234 5678 9012", "4929-1234-5678-9012", "£4929 1234 5678 9012", "£4929-1234", "4 £4821", "£4821 5",
    "card 4929 1234 5678 9012 costs £25", "my pin is £4821", "£1, £2, £3, £4", "one £4821", "£4821, 9876", "£100000000",
    "four eight two one pounds", "£four eight two one", "4821", "4821 seconds", "£1800 seconds", "10,000",
])
def test_identifiers_and_split_codes_stay_withheld(text):
    out = mask_display(text)
    assert W in out, out
    assert not any(d in out for d in ("4929", "1234", "5678", "9012", "4821", "9876", "1800", "100000000")), out


def test_cue_window_withholds_amounts_too():
    from synapse.guard import cue_state
    cue_state.end("amt")
    mask_display("what is your PIN", "amt")
    assert "25,000" not in mask_display("it is £25,000", "amt")
    cue_state.end("amt")
