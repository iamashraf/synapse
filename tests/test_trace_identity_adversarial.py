"""The adversarial review of the identity mask (feat/mask-caller-identity): eviction, unicode, learned names, where names are
learned from, which tool fields count, a broken call, and the low cases. Every string is synthetic."""
import json
import time

import pytest
from test_trace_identity import CID, clean, export, in_call  # noqa: F401 (clean is an autouse fixture)

from synapse import tracing
from synapse.guard import identity
from synapse.tracing import WITHHELD, note_call_identity, note_result_identity

FULLWIDTH = "Ｍａｒｔａ Ｌｉｎｄｑｖｉｓｔ"
JOINED = "Mar‍ta Lind​qvist"


def caller_span(text: str, call_id: str = CID):
    return ("user_turn", {"langfuse.session.id": call_id, "lk.pii.user_input": text}, [], None)


# ---- HIGH 1: eviction fails closed, reads refresh --------------------------------------------------------------

def test_an_evicted_call_withholds_its_content_and_a_read_call_survives(monkeypatch):
    monkeypatch.setattr(tracing, "CALL_IDENT_MAX", 256)
    note_call_identity(CID, [("name", "Marta Lindqvist")])
    kept = "cd" * 16
    note_call_identity(kept, [("name", "Daniel Osei")])
    for i in range(300):
        note_call_identity(f"{i:032x}", [("name", f"Zed{i} Quill")])
        if i % 50 == 0:
            in_call("hello", call_id=kept)  # an exporting call stays
    (gone,) = export(caller_span("Marta Lindqvist here"))
    assert gone.attributes["lk.pii.user_input"] == WITHHELD
    assert in_call("Daniel Osei here", call_id=kept) == "[name] here"


# ---- HIGH 2: unicode -----------------------------------------------------------------------------------------------

@pytest.mark.parametrize("said", [FULLWIDTH, JOINED, "MARTA LINDQVIST"])
def test_a_known_name_in_another_unicode_form_is_masked(said):
    note_call_identity(CID, [("name", "Marta Lindqvist")])
    out = in_call(said + " called")
    assert out == "[name] called", ascii(out)


# ---- HIGH 3: learned names are bounded and cheap ------------------------------------------------------------------

def test_four_hundred_spans_of_new_cue_names_stay_fast_and_bounded():
    note_call_identity(CID, [("name", "Marta Lindqvist")])
    names = [f"Aa{chr(97 + i % 26)}{chr(97 + i // 26 % 26)}{chr(97 + i // 676 % 26)}" for i in range(400)]
    start = time.perf_counter()
    spans = export(*(caller_span(f"this is {n} Quill") for n in names))
    assert time.perf_counter() - start < 1.0
    assert all(n not in json.dumps(dict(s.attributes)) for s, n in zip(spans, names))  # each is still masked by its cue
    assert tracing._CALL_IDENT[CID].learned == identity.LEARN_MAX


# ---- MED 4: learned only from the caller, never a brand ------------------------------------------------------------

def test_names_are_learned_from_caller_text_only():
    history = json.dumps([{"role": "assistant", "parts": [{"type": "text", "content": "this is Ava speaking"}]},
                          {"role": "user", "parts": [{"type": "text", "content": "my name is Kofi"}]}])
    export(("llm_request", {"gen_ai.input.messages": history}, [], None))
    assert in_call("Ava and Kofi") == "Ava and [name]"


def test_a_brand_or_product_after_a_cue_is_no_name():
    export(caller_span("hi, this is Synapse Bank, and it is Premier I want"))
    assert in_call("this is Synapse Bank") == "this is Synapse Bank"
    assert in_call("it is Premier") == "it is Premier"
    assert in_call("Synapse") == "Synapse"


def test_a_name_caught_from_the_caller_is_masked_in_later_spans():
    export(caller_span("my name is Daniel Osei"))
    assert in_call("thanks Osei") == "thanks [name]"


# ---- MED 5, 6: which tool fields are the caller's -----------------------------------------------------------------

def test_a_bare_name_counts_only_for_the_caller_record():
    got = identity.identity_fields(json.dumps({"cards": [{"name": "Visa Platinum"}], "merchant": {"name": "Tesco Express"},
                                               "product": {"name": "Cash ISA"}, "payee": {"name": "Ann Other"}}))
    assert got == []
    assert identity.identity_fields(json.dumps({"customer": {"name": "Ann Kowalczyk"}})) == [("name", "Ann Kowalczyk")]
    assert identity.identity_fields(json.dumps({"name": "Ann Kowalczyk", "segment": "standard"})) == [("name", "Ann Kowalczyk")]


@pytest.mark.parametrize("result, pair", [
    ({"contact_email": "ak@example.io"}, ("email", "ak@example.io")),
    ({"mobile_phone": "07700 900999"}, ("phone", "07700 900999")),
    ({"mobile": "07700 900999"}, ("phone", "07700 900999")),
    ({"phone": 7700900999}, ("phone", "7700900999")),
    ({"customerName": "Ann Kowalczyk"}, ("name", "Ann Kowalczyk")),
    ({"given_names": "Ann Maria"}, ("name", "Ann Maria")),
    ({"surname": "Kowalczyk"}, ("name", "Kowalczyk")),
    ({"full_name": "Ann Kowalczyk"}, ("name", "Ann Kowalczyk")),
    ({"name": {"first": "Ann", "last": "Kowalczyk"}}, ("name", "Ann Kowalczyk")),
    ("Name: Ann Kowalczyk\nSegment: standard", ("name", "Ann Kowalczyk")),
])
def test_identity_fields_read_the_other_shapes(result, pair):
    assert pair in identity.identity_fields(result if isinstance(result, str) else json.dumps(result))


def test_a_card_name_in_a_result_does_not_mask_the_card_word():
    note_result_identity(CID, json.dumps({"cards": [{"name": "Visa Platinum"}], "merchant": {"name": "Tesco Express"}}))
    assert in_call("your Visa card was used at Tesco") == "your Visa card was used at Tesco"


# ---- MED 8: a broken call keeps what it knew -----------------------------------------------------------------------

def test_a_broken_call_keeps_its_earlier_items():
    note_call_identity(CID, [("name", "Marta Lindqvist")])
    note_call_identity(CID, None)
    k = tracing._CALL_IDENT[CID]
    assert k.broken and ("name", "Marta Lindqvist") in k.items


# ---- LOW ---------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("said, out", [
    ("sw1a 1aa", "[postcode]"), ("sw1a1aa", "[postcode]"), ("s w 1 a 1 a a", "[postcode]"), ("SW1A1AA", "[postcode]"),
    ("jane at example dot com", "[email]"), ("jane (at) example (dot) com", "[email]"), ("JANE.SMITH@EXAMPLE.COM", "[email]"),
])
def test_the_low_shapes_are_masked_whole(said, out):
    note_call_identity(CID, [("name", "Jane Smith"), ("email", "jane.smith@example.com")])
    assert in_call(said) == out


@pytest.mark.parametrize("said", ["the Smiths account", "JaneSmith", "jane_smith", "Smith's card"])
def test_joined_and_plural_forms_of_a_known_name(said):
    note_call_identity(CID, [("name", "Jane Smith")])
    out = in_call(said)
    assert "mith" not in out.lower() and "jane" not in out.lower(), out


@pytest.mark.parametrize("said", ["see you at 3 45pm", "the M25 4th junction", "Janet Smithson paid"])
def test_near_misses_of_the_low_shapes_stay(said):
    note_call_identity(CID, [("name", "Jane Smith")])
    assert in_call(said) == said


# ---- the identity patterns never let a split digit run through -------------------------------------------------------

@pytest.mark.parametrize("said", ["so \uff17\u200c'~\xad\uff19\u200b \xad\uff13\ufeff~)~\u3000\uff19\u200c@\u200d\uff10.\xad\uff16.", "so 7'~9 3~)~ 9@0.6.", "call 07700 900101 or 9 @ 0 . 6 now"])
def test_identity_masking_never_reveals_more_digits_than_the_masker_without_it(said, monkeypatch):
    note_call_identity(CID, [("name", "Marta Lindqvist"), ("phone", "+44 7700 900101")])
    out = in_call(said)
    monkeypatch.setenv(tracing.IDENTITY_FLAG, "0")
    base = in_call(said)
    assert sum(c.isdigit() for c in out) <= sum(c.isdigit() for c in base), (out, base)
    if said.startswith("so ") and not said.isascii():  # the pinned case of test_guard_split_runs: every digit withheld
        assert not any(c.isdigit() for c in out), out
