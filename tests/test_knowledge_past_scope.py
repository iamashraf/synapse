"""Searching._past: the period leaves the process only for a plain question about the document. A year near a secret cue, or in a call state that collects one, is withheld."""
from datetime import date
from types import SimpleNamespace

import pytest

from synapse.guard import cue_state
from synapse.knowledge.pastrange import PastRange
from synapse.workers import knowledge_search as ks
from synapse.workers.knowledge_search import Searching

CALL = "c-past-scope"


@pytest.fixture(autouse=True)
def _today(monkeypatch):
    monkeypatch.setattr(ks, "utc_today", lambda: date(2026, 12, 24))
    cue_state.end(CALL)
    yield
    cue_state.end(CALL)


def past(raw):
    me = SimpleNamespace(session=SimpleNamespace(userdata=SimpleNamespace(call_id=CALL)))
    return Searching._past(me, raw)


@pytest.mark.parametrize("raw", ["my memorable year was in 1985", "the answer is in 1999", "in 1999 for verification"])
def test_a_year_near_a_secret_is_no_period(raw):
    assert past(raw) in (None, PastRange())   # at most that it is a past question, never a year


@pytest.mark.parametrize("raw", ["what was the answer in 1999", "I was born in 1985, what was the fee in 2025", "what was it on the card in 1999", "what was the card number in 1985",
                                 "what were the security digits in 2023", "in 1999 what was the memorable number"])
def test_a_past_question_with_a_secret_cue_sends_only_that_it_is_past(raw):
    assert past(raw) == PastRange()


def test_a_year_while_a_cue_window_is_open_is_withheld():
    cue_state.step(CALL, "what is your pin")
    assert past("what was the fee in 1999") == PastRange()


@pytest.mark.parametrize("raw,want", [("what was the fee back in 2025", 2025), ("what was the fee in 2024", 2024), ("what was the card fee in 2025", 2025),
    ("back in 2025 how much did you take for each cash withdrawal abroad on the everyday card", 2025),   # a172
    ("I'm checking my old statement, what was the late fee on a credit card last year", 2025)])   # a174
def test_a_plain_past_question_keeps_its_year(raw, want):
    assert past(raw) == PastRange(date(want, 1, 1), date(want, 12, 31))
