"""past_range: the period a past-period question names, on UTC dates. The questions are the tune set's and a runbook's."""
from datetime import date

import pytest

from synapse.knowledge.answers import asks_about_past
from synapse.knowledge.pastrange import PastRange, past_range

TODAY = date(2026, 12, 23)
Y2025 = PastRange(date(2025, 1, 1), date(2025, 12, 31))


@pytest.mark.parametrize("text,want", [
    ("back in 2025 how much did you take for each cash withdrawal abroad on the everyday card", Y2025),   # a172
    ("I'm checking my old statement, what was the late fee on a credit card last year", Y2025),   # a174
    ("how much was a sepa payment to Europe in 2025", Y2025),   # a180
    ("what was the price of a standard swift payment last year", Y2025),   # a181
    ("what was the restart step the year before 2026", Y2025),
    ("what was it the year before last", PastRange(date(2024, 1, 1), date(2024, 12, 31))),
    ("what did the runbook say before 2025", PastRange(None, date(2024, 12, 31))),
    ("what changed between 2023 and 2025", PastRange(date(2023, 1, 1), date(2025, 12, 31))),
    ("when did the old card fee table stop applying", PastRange()),   # a179
    ("which dates did the old overseas payment fees cover", PastRange()),   # a190
    ("what did it used to cost", PastRange()),
    ("show the previous edition of the runbook", PastRange()),
])
def test_a_question_about_the_past_names_its_period(text, want):
    assert past_range(text, TODAY) == want


@pytest.mark.parametrize("text", ["what's the card fee abroad", "fees for 2026", "how do I restart the worker", "payments to my old account keep reaching me",
                                  "the limit is 1500 pounds", "what is planned for 2027",
                                  "can I transfer 2000 pounds today", "can I send 1999 to my savings", "can I pay 2024 euros", "is 2025 per month the fee"])   # an amount is no year
def test_a_present_question_is_not_past(text):
    assert past_range(text, TODAY) is None


def test_the_year_follows_the_utc_date_given():
    assert past_range("what was it last year", date(2027, 1, 1)) == PastRange(date(2026, 1, 1), date(2026, 12, 31))


def test_the_old_check_agrees_with_the_range():
    assert asks_about_past("when did the old card fee table stop applying", TODAY) and not asks_about_past("fees for 2026", TODAY)


@pytest.mark.parametrize("text", [
    "I opened my account in 2019, what is the overdraft fee",
    "I was born in 1985, can I open an account",
    "I have been a customer since 2015, what is the fee",
    "can I move from 2000 to 3000 pounds",
    "I want to pay 2000 to my landlord in 2000 instalments",
])   # a year with no past-tense frame about the document, or a year of the caller's own life, is no period
def test_a_year_of_the_callers_own_life_or_in_a_present_question_is_not_past(text):
    assert past_range(text, TODAY) is None


@pytest.mark.parametrize("text,want", [
    ("what changed since 2024", PastRange(date(2024, 1, 1), None)),
    ("what were the 2025 fees", Y2025),
    ("I was born in 1985, what was the fee in 2025", Y2025),
])
def test_a_year_about_the_document_is_a_period(text, want):
    assert past_range(text, TODAY) == want
