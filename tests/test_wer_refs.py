import json
import re
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import wer_refs  # noqa: E402
import wer_score as ws  # noqa: E402

COUNTS = {"card_last4": 30, "amount": 20, "dob": 20, "name": 20, "yes_no": 30, "cancel": 15, "sentence": 15}
ITEMS = wer_refs.build()


def test_counts_and_unique_ids():
    assert Counter(i["kind"] for i in ITEMS) == COUNTS
    assert len({i["id"] for i in ITEMS}) == len(ITEMS)


def test_well_formed_and_no_pin():
    for i in ITEMS:
        assert set(i) == {"id", "tier", "kind", "say_text", "ref_words", "critical", "trap"}
        assert i["ref_words"] and all(0 <= c < len(i["ref_words"]) for c in i["critical"])
        assert not re.search(r"\bpin\b", i["say_text"], re.I)
        if i["kind"] != "sentence":
            assert i["critical"]


def test_traps_marked():
    traps = [i for i in ITEMS if i["trap"]]
    assert len(traps) >= 20
    for i in ITEMS:  # every yes-in-a-longer-sentence and every "know" item is a trap
        toks = ws.normalise(i["say_text"])
        if i["kind"] == "yes_no" and (len(toks) > 3 or "know" in toks):
            assert i["trap"], i["id"]
    assert any(i["kind"] == "amount" and i["trap"] for i in ITEMS)


def test_card_ref_is_digit_words():
    for i in (x for x in ITEMS if x["kind"] == "card_last4"):
        assert [i["ref_words"][c] for c in i["critical"]] == ws.spoken_digits(ws.normalise(i["say_text"]))[-4:]
        assert all(w in ws.ONES for w in (i["ref_words"][c] for c in i["critical"]))


def test_say_text_normalises_to_ref_for_non_card():
    for i in (x for x in ITEMS if x["kind"] not in ("card_last4",)):
        assert ws.normalise(i["say_text"]) == i["ref_words"], i["id"]


def test_deterministic_and_committed_file_matches():
    assert wer_refs.build() == ITEMS
    assert json.loads(wer_refs.OUT.read_text()) == ITEMS
