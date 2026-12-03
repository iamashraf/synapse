"""guard.mask_partial: the one masker for text that is still being spoken (a live, unfinished transcript line).

Masking is a trust boundary: a partial must never show a number that the final line would withhold, including a number
split over several partials. These are adversarial property tests: a seeded generator plus every character-level prefix,
compared with what mask_display withholds from the whole text, with and without a live cue."""
import os
import random
import re

import pytest

from synapse.callstate.transcript import mask
from synapse.console.masking import mask_value
from synapse.guard import cue_state, mask_display, mask_partial

ONES = ["zero", "oh", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine"]
TEENS = ["ten", "eleven", "twelve", "thirteen", "fourteen", "fifteen", "sixteen", "seventeen", "eighteen", "nineteen"]
TENS = ["twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety"]
ORDINALS = ["first", "second", "third", "fourth", "fourteenth", "twentieth", "thirtieth", "21st", "3rd"]
MONTHS = ["January", "March", "may", "Dec", "sept"]
# number-bearing words a final can withhold; a partial may show one only as often as the final of the whole text does
SENSITIVE = set(ONES + TEENS + TENS + ["hundred", "thousand", "double", "triple"]) | {o.lower() for o in ORDINALS} | {m.lower() for m in MONTHS}
TOKEN = "tok_Zq81Lm40Rt"  # a call's worker token shape
KEYPAD = "kp9F3x7Q"

PIECES = (["4", "8", "2", "1", "48", "4821", "٤", "४", "４", "0"] + ONES + TEENS + TENS + ORDINALS + MONTHS
          + ["hundred", "thousand", "and", "double", "triple", " ", " ", " ", "-", "/", ".", ",", ";", ":"]
          + ["for", "to", "won", "O", "l", "my pin is", "the code is", "card ending", "born on", "account", "£", "250", "pounds",
             "CARD-12AB", "customer id C1234", "1990", "2026", "12/2025", TOKEN, KEYPAD, "no one", "okay", "thanks"])


def corpus(n: int, seed: int = 7) -> list[str]:
    rnd = random.Random(seed)
    out = []
    for _ in range(n):
        words = [rnd.choice(PIECES) for _ in range(rnd.randint(1, 9))]
        sep = rnd.choice([" ", " ", ", ", "-", " "])
        out.append(sep.join(words) + rnd.choice(["", " ", ".", "?"]))
    return out + [
        "my pin is four eight two one", "4 8 2 1", "4821", "my card number is 4111 1111 1111 1111",
        "the fourteenth of March nineteen eighty eight", "born 14 March 88", "double four eight two", "triple seven one",
        "card ending four four one seven", "my pin is 4", "my pin is 48", "١٢٣٤", "1990", "£2,500.00 on 3 May 2026",
        f"my token is {TOKEN} ok", f"keypad {KEYPAD} done", "twenty one forty eight", "one hundred and twenty three",
        "my pin is four eigh", "four eight two on", "the code is 482913", "sort code 20-00-00", "account 12345678",
        "it was the twenty first", "4​8​2​1", "4–8–2–1", "4_8_2_1",
    ]


def words(text: str) -> list[str]:
    return [w.lower() for w in re.findall(r"\w+", text)]


def sensitive(text: str) -> list[str]:
    """The number-bearing words of a text: any word with a digit, or a number, ordinal or month word."""
    return [w for w in words(text) if any(c.isdigit() for c in w) or w in SENSITIVE]


def finals(s: str) -> list[str]:
    """What the final line of `s` would show: without a cue, and inside a live cue window (strict)."""
    cue_state.end("t-diff")
    plain = mask_display(s)
    cue_state.step("t-diff", "please say your pin")
    strict = mask_display(s, "t-diff")
    cue_state.end("t-diff")
    return [plain, strict]


def prefixes(s: str):
    return (s[:i] for i in range(1, len(s) + 1))


CASES = corpus(int(os.environ.get("MASK_PARTIAL_N", "400")), int(os.environ.get("MASK_PARTIAL_SEED", "7")))  # a wider sweep: N=20000


@pytest.mark.parametrize("s", CASES)
def test_no_digit_ever_leaks(s):
    """P1: no prefix of any text shows a digit of any script."""
    for p in prefixes(s):
        text, _ = mask_partial(p)
        assert not any(c.isdigit() for c in text), (p, text)


@pytest.mark.parametrize("s", CASES)
def test_no_partial_shows_what_the_final_withholds(s):
    """P3, differential: every number-bearing word a partial shows, the final of the whole text shows at least as often,
    in both cue states. A number split across partials is therefore never readable before the final."""
    allowed = [sensitive(f) for f in finals(s)]
    for p in prefixes(s):
        shown = sensitive(mask_partial(p)[0])
        for ok in allowed:
            for w in set(shown):
                assert shown.count(w) <= ok.count(w), (p, w, mask_partial(p)[0])


def test_split_number_across_partials_never_readable():
    """A PIN said in pieces: each growing partial is masked whole, so no piece is ever readable."""
    raw = ""
    for piece in ["my ", "pin ", "is ", "fo", "ur ", "ei", "ght ", "tw", "o ", "o", "ne"]:
        raw += piece
        text, _ = mask_partial(raw)
        assert not set(words(text)) & {"four", "eight", "two", "one", "fo", "ei", "tw"}, (raw, text)


@pytest.mark.parametrize("s", CASES)
def test_no_secret_value_leaks(s):
    """P2: neither token value, nor any 4-character piece of one, appears in a partial."""
    for p in prefixes(s):
        text, _ = mask_partial(p, (TOKEN, KEYPAD))
        for tok in (TOKEN, KEYPAD):
            assert not any(tok[i:i + 4] in text for i in range(len(tok) - 3)), (p, text)


@pytest.mark.parametrize("s", CASES)
def test_idempotent(s):
    """P4: masking a partial's text again changes nothing."""
    text, _ = mask_partial(s)
    assert mask_partial(text + " ")[0] == text


@pytest.mark.parametrize("s", CASES)
def test_layers_agree(s):
    """P8: call-state's non-final mask and the console's mask leave a worker partial unchanged."""
    for p in list(prefixes(s))[::3]:
        text, _ = mask_partial(p)
        assert mask(text, final=False) == text
        assert mask_value({"text": text})["text"] == text


def test_never_touches_cue_state():
    cue_state.end("t-cue")
    for _ in range(10):
        mask_partial("my pin is 4821")
    assert cue_state.step("t-cue", "hello") is False


@pytest.mark.parametrize("raw,text,held", [
    ("hello the", "hello", False),                         # an unfinished word waits
    ("hello there ", "hello there", False),
    ("my pin is 48", "my pin is", True),                   # a number still growing: held, never shown
    ("my pin is four eight ", "my pin is", True),
    ("card 4-8/2.", "card", True),
    ("it costs 250 pounds today", "it costs [number withheld] pounds", False),  # a finished number is masked, not held
    ("it costs 250 pounds", "it costs", True),             # "pounds" may still grow, so 250 is the tail again
    ("", "", False),
    ("I can explain the ", "I can explain", False),       # a held "the" or month is not a number being heard
    ("we sent it in March ", "we sent it in", False),
])
def test_hold_back(raw, text, held):
    assert mask_partial(raw) == (text, held)
