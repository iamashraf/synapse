import pytest
from knowledge_fakes import count_words
from synapse.knowledge.trim import trim_passage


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


@pytest.mark.parametrize("asked,word", [("rates", "rate"), ("charge", "charges"), ("customers", "customer"), ("transfer", "transfers"), ("considered", "consider")])
def test_plain_endings_meet_in_either_direction(asked, word):
    text = f"Intro words here. The {word} is shown. Branches open at 9."
    assert trim_passage(text, asked, 4, count_words) == f"The {word} is shown."


@pytest.mark.parametrize("asked,word", [("apply", "app"), ("early", "ear"), ("number", "numb"), ("offer", "off")])
def test_a_different_word_that_shares_letters_does_not_meet(asked, word):
    text = f"Intro words here. The {word} is shown. Branches open at 9."
    assert trim_passage(text, asked, 4, count_words) == "Intro words here."


def test_a_rare_shared_word_outranks_two_common_ones():
    common = " ".join(f"Premier account note {n}." for n in range(6))
    text = f"{common} Lounge visits are six. Branches open at 9."
    assert trim_passage(text, "premier account lounge", 4, count_words) == "Lounge visits are six."
