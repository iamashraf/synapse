import pytest
from knowledge_fakes import count_words
from synapse.knowledge.trim import split_units, trim_passage


def test_short_text_unchanged():
    assert trim_passage("A SWIFT payment costs £15.", "swift", 160, count_words) == "A SWIFT payment costs £15."


def test_keeps_relevant_sentences_in_order():
    text = "Intro words here. SEPA payments are free. A SWIFT payment costs £15. Branches open at 9."
    assert trim_passage(text, "how much is a swift payment", 8, count_words) == "A SWIFT payment costs £15."


def test_document_order_kept_for_several_units():
    text = "Alpha one. Filler words here. Beta two. Gamma three."
    assert trim_passage(text, "gamma alpha", 4, count_words) == "Alpha one. Gamma three."


def test_table_rows_keep_header():
    table = "| Fee | Amount |\n|---|---|\n| SWIFT | £15 |\n| SEPA | £0 |\n| Draft | £20 |"
    out = trim_passage(table, "swift", 12, count_words)
    assert out.splitlines() == ["| Fee | Amount |", "|---|---|", "| SWIFT | £15 |"]


def test_no_match_keeps_start():
    assert trim_passage("One two three. Four five six.", "zebra", 3, count_words) == "One two three."


def test_one_unit_over_the_cap_is_cut_to_fit():
    assert count_words(trim_passage("one two three four five six seven", "seven", 3, count_words)) <= 3


def test_a_question_word_matches_another_form_of_it():
    text = "Intro words here. Applicants are 18 or older. Branches open at 9."
    assert trim_passage(text, "how old", 6, count_words) == "Applicants are 18 or older."


@pytest.mark.parametrize("asked,word", [("rates", "rate"), ("charge", "charges"), ("customers", "customer"), ("transfer", "transfers"), ("considered", "consider"),
                                        ("monthly", "month"), ("month", "monthly"), ("signed", "signing"), ("trace", "tracing"), ("percent", "0%")])
def test_plain_endings_meet_in_either_direction(asked, word):
    text = f"Intro words here. The {word} is shown. Branches open at 9."
    assert trim_passage(text, asked, 4, count_words) == f"The {word} is shown."


@pytest.mark.parametrize("asked,word", [("apply", "app"), ("early", "ear"), ("number", "numb"), ("offer", "off")])
def test_a_different_word_that_shares_letters_does_not_meet(asked, word):
    text = f"Intro words here. The {word} is shown. Branches open at 9."
    assert trim_passage(text, asked, 4, count_words) == "Intro words here."


def test_a_rare_shared_word_outranks_two_common_ones():
    common = " ".join(f"Premier account note {n}." for n in range(6))
    text = f"{common} Lounge visits are 6. Branches open at 9."
    assert trim_passage(text, "premier account lounge", 4, count_words) == "Lounge visits are 6."


def test_a_matching_sentence_with_a_figure_outranks_one_without():
    text = "Intro words here. The premier monthly fee is waived for students. The monthly fee is £12. Branches open at 9."
    assert trim_passage(text, "premier monthly fee", 6, count_words) == "The monthly fee is £12."


def test_a_smaller_unit_fills_the_room_a_bigger_one_left():
    text = "The fee is £12. The fee for a long and detailed service is £30 a year. The fee is waived."
    assert trim_passage(text, "fee", 8, count_words) == "The fee is £12. The fee is waived."


def test_collapsed_markdown_splits_into_headings_bullets_and_rows():
    text = ("# Card fees These apply. ## Limits | Limit | Amount | |---|---| | Cash per day | £1,000 | | Spend per day | £10,000 | "
            "The contactless limit is £100. - pay £3,000 a month, or - hold £50,000.")
    units = [(u.kind, u.text) for u in split_units([text], count_words, 10**9)]
    assert units == [("sentence", "# Card fees These apply."), ("sentence", "## Limits"), ("thead", "| Limit | Amount |\n|---|---|"),
                     ("row", "| Cash per day | £1,000 |"), ("row", "| Spend per day | £10,000 |"), ("sentence", "The contactless limit is £100."),
                     ("sentence", "- pay £3,000 a month, or"), ("sentence", "- hold £50,000.")]
    two = split_units(["| A | B | |---|---| | x | 1 | Then. | C | |---| | y |"], count_words, 10**9)
    assert [(u.kind, u.text) for u in two] == [("thead", "| A | B |\n|---|---|"), ("row", "| x | 1 |"), ("sentence", "Then."), ("thead", "| C |\n|---|"), ("row", "| y |")]
    out = trim_passage(text, "spend per day", 20, count_words).splitlines()
    assert out[:2] == ["| Limit | Amount |", "|---|---|"] and "| Spend per day | £10,000 |" in out   # a row travels with its header
