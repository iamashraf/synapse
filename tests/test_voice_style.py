from synapse.evals.voice_style import metrics, opener


def test_counts_fillers_acks_and_sentence_length():
    m = metrics(["Sure, let's sort that out.", "Okay. Branches open at 9am [1].", "Um, so it's done.", ""])
    assert m["replies"] == 3
    assert m["fillers_per_reply"] == round(1 / 3, 2)
    assert m["ack_rate"] == round(2 / 3, 2) and m["ack_kinds"] == {"sure": 1, "okay": 1}
    assert m["words_per_sentence"] == round((5 + 1 + 4 + 4) / 4, 1)  # the [1] marker is not a word


def test_filler_or_pause_inside_a_number_is_caught():
    for bad in ("Call 0800, um, 123 4567.", "It's four, uh, five six seven.", "Code 20... 45 77.", "Ring 0800 — 123."):
        assert metrics([bad])["filler_in_number"] == 1, bad
    assert metrics(["Call 0800 123 4567. Um, anything else?"])["filler_in_number"] == 0


def test_markup_the_tts_reads_aloud_is_counted_and_citations_are_not():
    assert metrics(['<break time="300ms"/> So, done. [laughter] *sighs*'])["markup"] == 3
    assert metrics(["Branches open at 9am [1]. Fees are £15 [2]."])["markup"] == 0
    assert metrics(["Well... okay."])["ellipses"] == 1


def test_opener_matches_whole_words_only():
    assert opener("Got it, one moment.") == "got it"
    assert opener("Righteous.") is None
