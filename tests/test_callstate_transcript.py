import re

import pytest

from synapse.callstate.transcript import MAX_LINES, MAX_TEXT, add_line, mask, view

CARD, SPACED, DASHED = "4111111111111111", "4111 1111 1111 1111", "4111-1111-1111-1111"
TOKEN = "tK3x9Qm2LpV7sWd4Yc8Zr1Ab"
FULLS = (CARD, SPACED, DASHED, TOKEN, "4821")


def clean(text: str) -> bool:
    return not any(f in text for f in FULLS)


@pytest.mark.parametrize("raw", [f"my card is {CARD}", f"it is {SPACED} ok", f"{DASHED}", f"token {TOKEN} here", "my pin is 4821"])
def test_planted_values_never_survive(raw):
    lines: list[dict] = []
    line = add_line(lines, "caller", raw, 0, "2026-11-13T18:00:00Z", (TOKEN,))
    assert clean(line["text"]) and clean(lines[0]["text"])
    assert all(clean(v["text"]) for v in view(lines, (TOKEN,)))
    assert add_line(lines, "caller", raw, 0, "2026-11-13T18:00:00Z", (TOKEN,)) is None
    assert all(clean(v["text"]) for v in view(lines))


def test_mask_is_idempotent():
    raw = f"pin 4821 card {SPACED} token {TOKEN}"
    once = mask(raw, (TOKEN,))
    assert mask(once, (TOKEN,)) == once and "[removed]" in once


def test_empty_secret_is_ignored():
    assert mask("hello", ("",)) == "hello"


def test_repeat_seq_changes_nothing():
    lines: list[dict] = []
    assert add_line(lines, "agent", "hi", 3, "t")
    assert add_line(lines, "agent", "hi again", 3, "t") is None and add_line(lines, "agent", "old", 2, "t") is None
    assert [l["text"] for l in lines] == ["hi"]


def test_ring_keeps_newest_200():
    lines: list[dict] = []
    for i in range(MAX_LINES + 5):
        add_line(lines, "caller", f"line {i}", i, "t")
    assert len(lines) == MAX_LINES and lines[0]["seq"] == 5 and lines[-1]["seq"] == MAX_LINES + 4
    assert lines[0]["cut"] == 5
    add_line(lines, "caller", "more", MAX_LINES + 5, "t")
    assert lines[0]["cut"] == 6 and not any("cut" in l for l in lines[1:])


def test_cut_happens_after_masking():
    text = "x" * (MAX_TEXT - 9) + " " + CARD + " tail"   # the number straddles the cut
    line = add_line([], "caller", text, 0, "t")
    assert len(line["text"]) <= MAX_TEXT and "4111111" not in line["text"] and "1111111111" not in line["text"]


@pytest.mark.parametrize("who", ["system", "", "Caller"])
def test_bad_who_rejected(who):
    with pytest.raises(ValueError):
        add_line([], who, "hi", 0, "t")


@pytest.mark.parametrize("seq", [-1, True, "1"])
def test_bad_seq_rejected(seq):
    with pytest.raises(ValueError):
        add_line([], "agent", "hi", seq, "t")


def test_view_shape_and_remask_on_read():
    lines = [{"seq": 0, "at": "t", "who": "agent", "text": f"raw {CARD} leaked into storage"}]
    assert view(lines) == [{"seq": 0, "at": "t", "who": "agent", "text": view(lines)[0]["text"], "truncated": False, "final": True}] and clean(view(lines)[0]["text"])


SPOKEN = [
    "my pin is one two three four",
    "the pin is oh four double five",
    "passcode: nine eight seven six five",
    "my card is four one one one one one one one one one one one one one one one",
    "card four one one one, one one one one, one one one one, one one one one",
    "double four double four double four double four",
    "triple seven triple seven two two",
    "four one one one 1111 1111 one one one one",
    "4111 one one one one one one one",
    "it ends in ending one two three four",
    "the last four digits are oh four two seven",
    "my pin is 4, 8, 2, 1.", "pin: 48 21", "4821.", "Four eight two one.", "my PIN is forty-eight twenty-one",
    "pin is four eight two one five six seven", "4111, 1111, 1111, 1111", "4111.1111.1111.1111",
    "your card ending 1111", "card ending in 1234", "4111 1111 1111 1111", "my pin is 4 8 2 1",
]


@pytest.mark.parametrize("raw", SPOKEN)
def test_numbers_said_as_words_are_removed_before_storage(raw):
    lines: list[dict] = []
    line = add_line(lines, "caller", raw, 0, "t")
    for word in ("one", "two", "three", "four", "five", "double", "triple", "seven", "nine", "oh", "1111"):
        # a spoken number's words are gone; the cue words and plain prose around it stay
        assert f" {word} " not in f" {line['text'].lower()} " or word == "four" and "last four" in line["text"].lower()
    assert "[number withheld]" in line["text"] and not re.search(r"\d{4}", line["text"])  # not even a last four survives
    assert view(lines)[0]["text"] == line["text"]
    assert mask(line["text"]) == line["text"]


@pytest.mark.parametrize("raw", [
    "oh I see, thank you", "I have two or three accounts", "one two three", "call me in two weeks",
    "about one hundred and fifty pounds",
])
def test_ordinary_speech_is_left_alone(raw):
    assert mask(raw) == raw
