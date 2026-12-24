"""Caller secrets stay masked on every path: a year exemption or a published-number allow-list that widens fails here.
The forms and paths are the 2026-12-24 masker audit's matrix; each row also holds for the numbers an agent may keep."""
import re
import uuid

import pytest

from synapse.callstate.transcript import add_line, mask as store_mask
from synapse.guard import mask_display, mask_keeping_numbers, mask_search, mask_speech, public_numbers
from synapse.tracing import mask_text

NUMBER_WORDS = r"(?:zero|oh|one|two|three|four|five|six|seven|eight|nine)"
BANK_PASSAGE = "Call us on 020 7946 0100, open 8am to 8pm."

# (text, the digits that must not survive five in a row, a short secret that must not survive at all)
SECRETS = {
    "card plain": ("my card is 4111111111111111", "4111111111111111", None),
    "card spaced": ("my card is 4111 1111 1111 1111", "4111111111111111", None),
    "card dashed": ("card 4111-1111-1111-1111", "4111111111111111", None),
    "card dotted": ("it's 4111.1111.1111.1111", "4111111111111111", None),
    "card 13 digits": ("number 4222222222222", "4222222222222", None),
    "card 19 digits": ("number 6011000990139424123", "6011000990139424123", None),
    "card then number": ("4111111111111111 is the number", "4111111111111111", None),
    "STT single digits": ("4 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1", "4111111111111111", None),
    "account": ("it's 87654321", "87654321", None),
    "sort code and account": ("sort code 20-40-60 and account 87654321", "87654321", None),
    "sort code spaced": ("sort code 20 40 60 account number 87654321", "87654321", None),
    "expiry and cvv": ("card 4111 1111 1111 1111 expiry 12/27 cvv 123", "4111111111111111", "123"),
    "pin": ("my PIN is 4821", "4821", "4821"),
    "dob numeric": ("born 12 03 1985", "12031985", "1985"),
    "dob month name": ("I was born on 12 March 1985", "12031985", "1985"),
    "iban": ("my IBAN is GB82WEST12345698765432", "12345698765432", None),
    "ssn-like": ("my number is 123-45-6789", "123456789", None),
}
WORD_SECRETS = {
    "number words": "four one one one one one one one one one one one one one one one",
    "double four": "double four one one one one one one one one one one one one one one",
}


def windows(digits: str, n: int = 5) -> list[str]:
    return [digits[i:i + n] for i in range(len(digits) - n + 1)]


def survives(out: str, digits: str, short: str | None) -> bool:
    return any(w in re.sub(r"\D", "", out) for w in windows(digits)) or bool(short and re.search(rf"(?<!\d){short}(?!\d)", out))


def paths(text: str):
    call = uuid.uuid4().hex
    yield "mask_display", mask_display(text, uuid.uuid4().hex)
    yield "mask_search", mask_search(text, call)
    yield "transcript", store_mask(text, call_id=uuid.uuid4().hex)
    yield "trace", mask_text(text)
    yield "speech", mask_speech(text)


@pytest.mark.parametrize("name", SECRETS)
def test_a_secret_form_is_masked_on_every_path(name):
    text, digits, short = SECRETS[name]
    for path, out in paths(text):
        assert not survives(out, digits, short), (path, out)


@pytest.mark.parametrize("name", SECRETS)
def test_a_secret_form_stays_masked_beside_a_published_number_allow_list(name):
    text, digits, short = SECRETS[name]
    keep = public_numbers([BANK_PASSAGE])
    out = mask_keeping_numbers(text, keep, lambda t: mask_display(t, uuid.uuid4().hex))
    assert not survives(out, digits, short), out


@pytest.mark.parametrize("name", WORD_SECRETS)
def test_number_words_are_masked_on_every_path(name):
    for path, out in paths(WORD_SECRETS[name]):
        assert not re.search(rf"(?i)(?:\b{NUMBER_WORDS}\b[\s,-]*){{5,}}", out), (path, out)


def test_a_card_split_across_two_turns_is_masked_in_both_lines():
    lines: list[dict] = []
    call = uuid.uuid4().hex
    add_line(lines, "caller", "4111 1111", 0, "t", call_id=call)
    add_line(lines, "caller", "1111 1111", 1, "t", call_id=call)
    assert all("1111" not in l["text"] for l in lines), lines


@pytest.mark.parametrize("text", [
    "card 2025", "account 2025", "sort code 2025", "my pin is 2025", "born 1985", "in 2025-1234", "2025/12", "the 2025.5 rate", "2025",
    "my card is 4111111111111111 back in 2025", "my pin is 4821 and the fee in 2025",
])
def test_a_year_is_kept_only_standing_alone_outside_a_secret_cue(text):
    for path, out in paths(text):
        if path in ("mask_search", "transcript"):
            assert not re.search(r"(?<![\d-])(?:2025|1985)(?![\d-])", out), (path, out)


def test_a_year_in_a_question_is_withheld_in_the_search_query_the_store_and_the_display():
    q = "back in 2025 how much did you take for each cash withdrawal abroad on the everyday card"
    assert "2025" not in mask_search(q, uuid.uuid4().hex) and "2025" not in store_mask(q, call_id=uuid.uuid4().hex) and "2025" not in mask_display(q)


def test_the_trace_mask_withholds_every_amount_of_four_digits_and_a_card_beside_it():
    # content text in a trace fails safe: an amount costs a masked amount, a missed code a leaked one
    assert not re.search(r"50,000|25,000|1,000", mask_text("can I borrow £50,000 or £1,000 to £25,000"))
    assert "4111" not in mask_text("pay £50,000 from 4111111111111111")
    assert mask_text("my pin is 4821 on £50,000").count("4821") == 0


@pytest.mark.parametrize("text,gone", [
    ("it's 4111.1111.1111.1111", "4111"), ("sort code 20-40-60 and account 87654321", "20-40-60"), ("my IBAN is GB82WEST12345698765432", "GB82"),
    ("born 12 03 1985", "1985"), ("I was born on 12 March 1985", "1985"), ("card expiry 12/27 cvv 123", "123"), ("card expiry 12/27", "12/27"),
])
def test_speech_drops_what_it_never_says(text, gone):
    assert gone not in mask_speech(text), mask_speech(text)


@pytest.mark.parametrize("ni", ["QQ123456C", "QQ 12 34 56 C", "AB123456C", "ab123456c"])
def test_speech_drops_an_ni_number_whatever_its_prefix(ni):
    assert not re.search(r"\d|(?i:qq|ab)", mask_speech(f"your NI is {ni} thanks")), mask_speech(f"your NI is {ni} thanks")


def test_speech_never_says_a_withheld_marker():
    assert mask_speech("you can call on [number withheld] today and [withheld] too") == "you can call on today and too"


def test_speech_still_says_a_number_as_ending_and_leaves_plain_text_alone():
    assert mask_speech("Call 020 7946 0100 today.") == "Call ending zero one zero zero today."
    assert mask_speech("We open at 9am to 5pm, £1,240.50 on 6 Nov.") == "We open at 9am to 5pm, £1,240.50 on 6 Nov."


@pytest.mark.parametrize("line", ["My card is 4111 1111 1111 1234, opened in 2025", "my date of birth is 1985", "the account number 2025 4411 is mine", "card number 2025"])
def test_a_year_beside_a_card_account_or_birth_cue_is_withheld_in_the_model_line(line):
    from synapse.guard.slots import decide
    out = decide(line, (), "", None).masked
    assert "2025" not in out and "1985" not in out and "4111" not in out


def test_a_plain_year_in_a_question_is_withheld_in_the_model_line():
    from synapse.guard.slots import decide
    assert "2025" not in decide("What did card use abroad cost in 2025", (), "", None).masked
