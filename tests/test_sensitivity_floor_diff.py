"""The cue lists moved out of guard/__init__.py into the baseline (code) and the default policy (data). The regexes built from
them must find exactly what the old hand-written ones found. The old patterns are frozen here."""
import random
import re

from synapse import guard
from synapse.guard import vocab

OLD_CUE = re.compile(r"(?i)(?<![a-z])(?:p[ .\-]{0,2}i[ .\-]{0,2}n(?: ?code)?s?|pass ?code|password|cvv2?|cvc2?|cv2|cvn|csc|"
                     r"security[\s-]{0,3}(?:code|number)|verification[\s-]{0,3}code|one[\s-]{0,3}time[\s-]{0,3}code|otp|secret[\s-]{0,3}number|"
                     r"code on the back|digits on the back|(?:three|four|3|4)[\s-]{0,3}digits?(?: code)?|access code|card security number)(?![a-z])")
OLD_CARD = re.compile(r"(?i)(?<![a-z])(?:card[\s-]{0,3}(?:number[\s-]{0,3})?digits?|card[\s-]{0,3}number|long number on the front)(?![a-z])")
OLD_BIRTH = re.compile(r"(?i)(?<![a-z])(?:born|birth|birthday|dob|date of birth)(?![a-z])")
OLD_DATE = re.compile(r"(?i)(?<![a-z])(?:effective|from|until|valid|expires|expiry|to|before|after|by|on|since)(?![a-z])")
OLD_ID = re.compile(r"(?i)(?<![a-z])(?:ending|ends|last|id|account|acct|ref|reference|no|nr|number|customer|phone|tel|ext|extension)(?![a-z])")

PIECES = ["my", "pin", "p i n", "p.i.n", "pins", "PIN code", "passcode", "pass code", "password", "cvv", "cvv2", "cvc", "cv2", "cvn", "csc",
          "security code", "security number", "security-code", "verification code", "one time code", "one-time-code", "otp", "OTP",
          "secret number", "code on the back", "digits on the back", "three digits", "4 digit code", "four digit", "access code",
          "card security number", "card number", "card digits", "card number digits", "card-number", "long number on the front",
          "born", "birth", "birthday", "dob", "date of birth", "effective", "from", "until", "valid", "expires", "since", "to", "by",
          "ending", "ends", "last", "id", "account", "acct", "ref", "reference", "no", "nr", "number", "customer", "phone", "tel", "ext",
          "order", "is", "the", "hello", "four", "eight", "4821", "1 January 2026", "pinpoint", "spinning", "codex", "postcode",
          "passwords", "ends", "reference", ",", ".", "-", "\n"]


def corpus(n=4000):
    rng = random.Random(7)
    return [" ".join(rng.choice(PIECES) for _ in range(rng.randint(1, 7))) for _ in range(n)] + PIECES


def spans(rx, text):
    """Where the guard would find a match: the guard only asks whether one exists and where it starts (from the line start, or
    from a look-back position), never how far it runs."""
    return [(m.start() if (m := rx.search(text, at)) else None) for at in (0, len(text) // 2, max(0, len(text) - 24))]


def test_each_regex_finds_what_the_old_one_found():
    v = vocab.DEFAULT
    for text in corpus():
        assert spans(v.cue, text) == spans(OLD_CUE, text), text
        assert spans(v.card_cue, text) == spans(OLD_CARD, text), text
        assert spans(v.birth, text) == spans(OLD_BIRTH, text), text
        assert spans(v.date_context, text) == spans(OLD_DATE, text), text
        assert spans(v.id_word, text) == spans(OLD_ID, text), text


def test_the_guard_reads_the_default_vocabulary():
    assert guard._CUE is vocab.DEFAULT.cue and guard._BIRTH is vocab.DEFAULT.birth
    assert guard._DATE_CONTEXT is vocab.DEFAULT.date_context and guard._ID_WORD is vocab.DEFAULT.id_word
    assert guard._CARD_CUE is vocab.DEFAULT.card_cue


def test_default_numbers_are_the_old_ones():
    v = vocab.DEFAULT
    assert (v.min_digits, v.lines, v.digit_lines, v.seconds) == (4, 4, 12, 30)


def test_the_baseline_has_the_fixed_classes_and_a_stable_sha():
    from synapse.guard import sensitivity_baseline as b
    assert set(b.CLASSES) == {"pin", "otp", "cvv", "password", "card_number", "card_last4", "date_of_birth", "customer_id", "account_number"}
    assert re.fullmatch(r"[0-9a-f]{64}", b.SENSITIVITY_BASELINE_SHA)
