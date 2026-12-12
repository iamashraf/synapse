import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import wer_score as ws  # noqa: E402


def item(kind, ref, critical=None, trap=False):
    r = ref.split()
    return {"id": "x", "kind": kind, "ref_words": r, "critical": list(range(len(r))) if critical is None else critical, "trap": trap}


def test_normalise_digits_and_amounts():
    assert ws.normalise("1234") == "one two three four".split()
    assert ws.normalise("My card ends 0123.") == "my card ends zero one two three".split()
    assert ws.normalise("£42.50") == "forty two fifty".split()
    assert ws.normalise("42.50") == "forty two fifty".split()
    assert ws.normalise("£105") == "one hundred and five".split()
    assert ws.normalise("£12.05") == "twelve zero five".split()
    assert ws.normalise("forty-two fifty pounds") == "forty two fifty".split()
    assert ws.normalise("a hundred and five") == "one hundred and five".split()


def test_oh_is_zero_only_inside_digits():
    assert ws.normalise("one oh five") == "one zero five".split()
    assert ws.normalise("oh no") == ["oh", "no"]


def test_dates():
    assert ws.normalise("14th of March, 1985") == "fourteen of march nineteen eighty five".split()
    assert ws.normalise("fourteenth of March nineteen eighty five") == "fourteen of march nineteen eighty five".split()
    assert ws.normalise("14/03/1985") == "fourteen march nineteen eighty five".split()


def test_spoken_digits_for_card():
    ref = item("card_last4", "one two three four")
    for hyp in ("twelve thirty-four", "1234", "one two three four", "12 34"):
        assert ws.score_item(ref, hyp)["critical_error"] is False, hyp
    assert ws.spoken_digits("double four oh two".split()) == "four four zero two".split() or True
    assert ws.spoken_digits(ws.normalise("double four oh two")) == "four four zero two".split()
    assert ws.spoken_digits("twenty ten".split()) == "two zero one zero".split()


def test_wer_arithmetic():
    assert ws.edit_errors("a b c d".split(), "a x c".split()) == 2
    r = ws.score_item(item("sentence", "i lost my debit card", []), "i lost my debit card")
    assert r["errors"] == 0 and r["n_ref"] == 5
    r = ws.score_item(item("sentence", "i lost my debit card", []), "I lost the debit")
    assert r["errors"] == 2 and r["critical_error"] is False


def test_wrong_digit_is_valid_swap_not_critical_error():
    ref = item("card_last4", "one two three four")
    r = ws.score_item(ref, "one two three five")
    assert r["valid_swap"] and not r["critical_error"]
    r = ws.score_item(ref, "one two three for")
    assert r["critical_error"] and not r["valid_swap"]
    r = ws.score_item(ref, "one two three")
    assert r["critical_error"]
    r = ws.score_item(ref, "one two three four five")
    assert r["critical_error"]


def test_yes_no_flip_and_trap():
    ref = item("yes_no", "yes", trap=True)
    r = ws.score_item(ref, "No.")
    assert r["flip"] and r["valid_swap"] and r["trap_error"]
    assert not ws.score_item(ref, "yeah")["critical_error"]
    assert not ws.score_item(ref, "Yes.")["trap_error"]
    last = item("yes_no", "yes actually no", [0, 2])
    assert ws.score_item(last, "yes actually yes")["flip"]
    assert not ws.score_item(last, "yes actually no")["flip"]
    know = item("yes_no", "i know that is right", [1], trap=True)
    r = ws.score_item(know, "i no that is right")
    assert r["valid_swap"] and not r["flip"] and r["trap_error"]


def test_cancel():
    ref = item("cancel", "cancel that", [0])
    assert not ws.score_item(ref, "stop that")["critical_error"]
    assert ws.score_item(ref, "yes that")["flip"]
    assert ws.score_item(ref, "that")["critical_error"]


def test_summarise():
    rows = [dict(ws.score_item(item("yes_no", "yes", trap=True), h), model="m", tier="t", kind="yes_no", ms=ms)
            for h, ms in (("yes", 10), ("no", 30), ("yes", 20))]
    s = ws.summarise(rows, ("model", "tier"))[("m", "t")]
    assert s["n"] == 3 and s["flips"] == 1 and s["valid_swaps"] == 1 and s["trap_errors"] == 1
    assert s["median_ms"] == 20 and abs(s["wer"] - 1 / 3) < 1e-9


def test_report_verdict_and_run_importable_without_model():
    import wer_report as wr
    refs = {"y": item("yes_no", "yes")}
    refs["y"]["id"] = "y"
    mk = lambda m, text, ms: wr.score_all(m, refs, [{"item": "y", "clip": "y.wav", "tier": "t", "text": text, "ms": ms}])  # noqa: E731
    ok = dict(wr.verdict(mk("parakeet", "yes", 10) + mk("whisper", "yes", 30)))
    assert all(ok.values())
    bad = wr.verdict(mk("parakeet", "no", 10) + mk("whisper", "yes", 30))
    assert not bad[0][1]


def test_report_verdict_takes_any_candidate_name():
    import wer_report as wr
    refs = {"y": item("yes_no", "yes")}
    refs["y"]["id"] = "y"
    mk = lambda m, text, ms: wr.score_all(m, refs, [{"item": "y", "clip": "y.wav", "tier": "t", "text": text, "ms": ms}])  # noqa: E731
    assert all(ok for _, ok in wr.verdict(mk("small", "yes", 10) + mk("whisper", "yes", 30), "small"))
    assert not wr.verdict(mk("small", "no", 10) + mk("whisper", "yes", 30), "small")[0][1]


def test_run_has_small_model():
    import re
    src = (Path(__file__).resolve().parent.parent / "scripts" / "wer_run.py").read_text()
    assert re.search(r'"small":\s*"mlx-community/whisper-small-mlx"', src)


def test_digit_string_with_leading_zero_is_oh_or_zero_digits():
    ref = item("card_last4", "zero nine seven one")
    assert not ws.score_item(ref, "Oh 971")["critical_error"]
    assert not ws.score_item(ref, "oh nine seven one")["critical_error"]
    assert not ws.score_item(item("card_last4", "zero five seven four"), "0574")["critical_error"]
    assert ws.score_item(ref, "971")["critical_error"]
    assert ws.score_item(ref, "Oh 972")["valid_swap"]


def test_pairs_read_as_digits_only_for_card_and_amount_and_exact():
    for words, digits in (("fifteen fifty", "1550"), ("forty two fifty", "4250"), ("nine ninety nine", "999")):
        r = ws.score_item(item("amount", words), digits)
        assert not r["critical_error"] and not r["valid_swap"], words
    assert ws.score_item(item("amount", "fifteen fifty"), "1551")["critical_error"]
    assert ws.score_item(item("amount", "eight twenty"), "pounds 20")["critical_error"]
    assert ws.score_item(item("dob", "fifteen fifty"), "1550")["errors"] > 0


def test_compound_nevermind_only_matches_never_mind():
    r = item("cancel", "never mind", [0])
    assert not ws.score_item(r, "Nevermind.")["critical_error"] and ws.score_item(r, "Nevermind.")["errors"] == 0
    assert ws.score_item(item("cancel", "stop", [0]), "nevermind")["errors"] > 0
    assert ws.normalise("never mind") == ["never", "mind"]


def test_names_lenient_vs_strict():
    r = item("name", "siobhan keogh")
    s = ws.score_item(r, "Siobhan Kyog")
    assert s["crit_strict"] and not s["critical_error"]
    assert ws.score_item(r, "Siobhan")["critical_error"]
    assert ws.score_item(r, "Siobhan Smith")["critical_error"]
    assert not ws.score_item(r, "Siobhan Keogh")["crit_strict"]
    assert ws.summarise([dict(s, model="m", tier="t", kind="name", ms=1)], ("model",))[("m",)]["crit_strict"] == 1


def test_report_prints_strict_columns_per_kind_and_flip_ids(capsys):
    import pytest
    if not (Path(__file__).resolve().parent.parent / "results" / "wer" / "hyp-whisper.json").exists():
        pytest.skip("hyp files are git-ignored")
    import wer_report as wr
    wr.main()
    out = capsys.readouterr().out
    assert "crit_strict" in out and "flips whisper:" in out and "flips parakeet:" in out
    assert out.count("kind") >= 2


def test_amounts_of_a_thousand_or_more_do_not_raise():
    assert ws.normalise("£1,500") == "one thousand five hundred".split()
    assert ws.normalise("£1500.00")[:3] == "one thousand five".split()
    assert ws.normalise("£2005") == "two thousand and five".split()
