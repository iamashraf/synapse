"""A short digit run (a PIN, a card's last four) split by doubled or mixed separators, unicode digits or invisible
characters is withheld by every masking surface, with or without a cue."""
import json
import random

import pytest

from synapse import tracing
from synapse.callstate import transcript
from synapse.console import masking
from synapse.control import observers
from synapse.escalation import engine as esc
from synapse.guard import mask_display, redact_keypad
from synapse.workers import common

W = "[number withheld]"
SPLIT = [
    "4;;8;;2;;1",
    "4 - ; 8,,2 . 1",
    "4 ;; 8 ;; 2 ;; 1",
    "4__8__2__1",
    "4**8**2**1",
    "4 ;-; 8 ;-; 2 ;-; 1",
    "4,;8,;2,;1",
    "(4)(8)(2)(1)",
    "4 :; 8 :; 2 :; 1",
    "4​;​;8;;2;;1",           # zero-width spaces inside a doubled separator
    "4⁠;;8­;;2;;1",           # word joiner, soft hyphen
    "４;;８;;２;;１",                    # fullwidth
    "٤;;٨;;٢;;١",                        # Arabic-Indic
    "۴;;۸;;۲;;۱",                        # extended Arabic-Indic (Persian)
    "४;;८;;२;;१",                        # Devanagari
    "𝟒;;𝟖;;𝟐;;𝟏",                        # mathematical bold
    "4 ;\n; 8 ;; 2 ;; 1",                # a newline inside the separator
    "48;;21",
    "4;;821",
    "four;;eight;;two;;one",
    "4;;eight;;2;;one",
    "4––8——2−−1",  # en, em and minus dashes, doubled
    "4 ; 8　;;2;;1",       # no-break and ideographic spaces
    "4 😀 8 😀 2 😀 1",
    "4|;|8|;|2|;|1",
]
CONTEXTS = ["{}", "it is {} thanks", "ok so {}", "my pin is {}", "{}\nthat's it"]


@pytest.mark.parametrize("ctx", CONTEXTS)
@pytest.mark.parametrize("run", SPLIT)
def test_redact_keypad_withholds_a_split_run(run, ctx):
    out = redact_keypad(ctx.format(run))
    assert W in out and not any(c.isdigit() for c in out), out


def _surfaces():
    yield "mask_display", lambda t: mask_display(t)
    yield "mask_display call", lambda t: mask_display(t, "call-split")
    yield "transcript final", lambda t: transcript.mask(t)
    yield "transcript partial", lambda t: transcript.mask(t, final=False)
    yield "console mask_value", lambda t: masking.mask_value({"text": t})["text"]
    yield "console capped", masking.mask_capped
    yield "trace mask_text", tracing.mask_text
    yield "trace attribute", lambda t: tracing._mask({"lk.user_input": t})["lk.user_input"]
    yield "trace json", lambda t: tracing._mask({"lk.chat_ctx": json.dumps({"text": t})})["lk.chat_ctx"]
    yield "trace json ascii", lambda t: tracing._mask({"lk.chat_ctx": json.dumps({"text": t}, ensure_ascii=True)})["lk.chat_ctx"]
    yield "observer quote", lambda t: observers._quote(t, "caller_speech")
    yield "escalation attachment", lambda t: esc._masked({"summary": t})["summary"]
    yield "worker tool args", lambda t: common._mask_value({"a": t})["a"]


SURFACES = list(_surfaces())


@pytest.mark.parametrize("name,surface", SURFACES, ids=[n for n, _ in SURFACES])
@pytest.mark.parametrize("run", SPLIT)
def test_every_surface_withholds_a_split_run(name, surface, run):
    out = surface(f"caller said {run} ok")
    assert not any(c.isdigit() for c in out.replace("caller_speech", "")), (name, out)
    assert W in out and "eight" not in out, (name, out)


def test_resume_checkpoint_chain_withholds_a_split_run():
    # workers/resume.py writes mask_output(redact_keypad(...)) to memory
    from synapse.guard import mask_output
    out = mask_output(redact_keypad("caller: my card ends 1;;1;;1;;1\ncaller: 4 ;\n; 8 2 1"))
    assert not any(c.isdigit() for c in out), out


@pytest.mark.parametrize("value", ["4;;8;;2;;1", "4 - ; 8,,2 . 1", "4__8__2__1", "(4)(8)(2)(1)"])
def test_trace_plain_synapse_key_withholds_a_digits_only_value(value):
    # a synapse.* key on the plain list exports its value as written, unless it is only digits and separators
    assert tracing._mask({"synapse.outcome": value})["synapse.outcome"] == tracing.WITHHELD


def test_speech_mask_sees_through_invisible_characters():
    # the TTS path: a card number with zero-width spaces between its groups is read as "ending ..."
    from synapse.guard import mask_speech
    out = mask_speech("your card 4111​1111​1111​1111")
    assert "4111" not in out and "ending one one one one" in out, out


def test_staff_document_years_path_withholds_a_split_run():
    # mask_display(years=True): console DocMasked and the docstore title/preview
    out = masking.mask_doc_capped("the 2025 edition; 4;;8;;2;;1\npin 4 ;\n; 8 2 1")
    assert out.startswith("the 2025 edition; [number withheld]") and sum(c.isdigit() for c in out) == 4, out


@pytest.mark.parametrize("text", ["4;;8;;2;;1", "card ending 4;;8;;2;;1", "my pin is 4**8**2**1", "4111;;1111;;1111;;1111",
                                  "٤;;٨;;٢;;١"])
def test_chat_refuses_a_split_secret(text):
    # chat_secret shares the guard's runs, so a split code, card or cued PIN is refused as the plain one is
    from synapse.guard import chat_secret
    assert chat_secret(text)


@pytest.mark.parametrize("text", ["£120, £250", "12:30 works", "Option 1: 250", "I paid £12.50 then £3", "4;;8 split"])
def test_chat_does_not_refuse_ordinary_numbers(text):
    from synapse.guard import chat_secret
    assert not chat_secret(text)


# The cost of joining on any punctuation: short amounts in a list now count together. Pinned.
@pytest.mark.parametrize("text,expected", [("£120, £250", "£" + W), ("12%, 34%", W + "%"), ("(12) (34)", f"({W})"),
                                           ('"12", "34"', f'"{W}"'), ("items [12] and [34]", "items [12] and [34]")])
def test_cost_short_numbers_in_a_list_are_withheld(text, expected):
    assert mask_display(text) == expected


def test_hostile_separators_still_mask_the_digit():
    assert "4" not in mask_display("my pin is " + "4;;" * 5 + "x")


@pytest.mark.load_sensitive  # asserts a wall-clock bound
def test_hostile_separators_stay_linear():
    import time
    for text in ("4" + ";" * 100_000 + "x", "4;;" * 50_000, "4 :" * 50_000 + "x", "[number withheld];" * 20_000 + "4",
                 "my pin is " + "4;;" * 50_000 + "x", "my pin is 4" + ";" * 100_000 + "x"):
        t = time.perf_counter()
        mask_display(text)
        assert time.perf_counter() - t < 2, text[:20]


# Pinned as main had them before the fix: the 4-digit rule and its readable cases do not move.
CONTROLS = {
    "12.50": W,                     # an amount of 4 digits is withheld (failing safe)
    "£12.50": "£" + W,
    "£3.50": "£3.50",
    "12:30": "12:30",
    "meet at 9:05": "meet at 9:05",
    "Time:12:30": "Time:12:30",
    "1;2;3": "1;2;3",
    "2+2=4": "2+2=4",
    "press 1 then 2": "press 1 then 2",
    "482 pounds": "482 pounds",
    "step 2": "step 2",
    "lost_card unverified": "lost_card unverified",
    "14/03/2026": W,
    "call 0207-946-0000": "call " + W,
    "4;8;2;1": W,
    "4 -- 8 -- 2 -- 1": W,
    "4..8..2..1": W,
    "masking 4 or more digit runs becomes [number withheld]": "masking 4 or more digit runs becomes [number withheld]",
    "a 4;;8 split": "a 4;;8 split",                 # 2 digits only: below the bar
    "1;;2;;3": "1;;2;;3",                           # 3 digits only
    "Option 1: 250": "Option 1: 250",               # a colon with spaces only joins single digits
    "4 : 8 : 2 : 1": W,
}


@pytest.mark.xfail(strict=True, reason="known gap: digits with letters or words between them are not joined")
@pytest.mark.parametrize("text", ["4a8b2c1", "room 4 and 8 and 2 and 1", "4 then 8 then 2 then 1"])
def test_known_gap_words_between_digits(text):
    assert W in redact_keypad(text)


@pytest.mark.parametrize("text,expected", CONTROLS.items())
def test_controls_unchanged(text, expected):
    assert redact_keypad(text) == expected
    assert mask_display(text) == ("£12.50" if text == "£12.50" else expected)  # mask_display keeps a plain amount (guard/_hold_amounts)


def test_masking_is_idempotent_on_split_runs():
    for run in SPLIT:
        once = mask_display(f"x {run} y")
        assert mask_display(once) == once


def test_property_any_separator_mix_withholds_four_digits():
    """Seeded fuzz: 4 to 6 digits (ASCII or other scripts) joined by 1-4 random non-alphanumeric characters, invisible
    characters sprinkled in, in a random sentence: never a digit in the output of any surface."""
    rng = random.Random(20261128)
    seps = list(" ;;,.-_/|*+#~!?()[]{}<>'\"`^&%$£@=\\\n\t –—−　😀")
    invisible = ["​", "‌", "‍", "⁠", "﻿", "­", ""]
    zeros = [ord("0"), 0xFF10, 0x0660, 0x06F0, 0x0966, 0x1D7CE]  # ASCII, fullwidth, Arabic-Indic, Persian, Devanagari, math bold
    words = ["", "ok ", "it is ", "the number ", "so "]
    for _ in range(1500):
        zero = rng.choice(zeros)
        digits = [chr(zero + rng.randrange(10)) for _ in range(rng.randint(4, 6))]
        text = digits[0]
        for d in digits[1:]:
            sep = "".join(rng.choice(seps) for _ in range(rng.randint(1, 4)))
            text += rng.choice(invisible) + sep + rng.choice(invisible) + d
        text = rng.choice(words) + text + rng.choice(["", " thanks", "."])
        for name, surface in SURFACES:
            out = surface(text)
            assert not any(c.isdigit() for c in out.replace("caller_speech", "")), (name, repr(text), out)
