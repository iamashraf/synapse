"""Fee and limit answers survive the production trim on passages as citetrail serves them: the seed page with its whitespace collapsed."""
import json
import re
from pathlib import Path

import pytest

from synapse.knowledge import trim
from synapse.knowledge.trim import PASSAGE_TOKEN_CAP, render_units, split_units, trim_passage
from synapse.memory.embed import TokenCounter, model_dir

DOCS = Path(__file__).resolve().parent.parent / "seed" / "sample-bank" / "knowledge" / "docs"
FIGURE_QUESTIONS = Path(__file__).resolve().parent / "fixtures" / "trim_figure_questions.json"
PARAPHRASE = "shares no word with the answer sentence ('lower the limit after giving you 30 days' notice'); a word-overlap trim cannot find it"

GOLD = [   # (question, doc, expect): citetrail fee and limit fixtures, then live regressions
    ("can you shrink my overdraft without telling me", "arranged-overdraft", ["30 days' notice"]),
    ("how long do I get to move debt over from another card at nought percent", "credit-card-standard", ["18 months"]),
    ("what do I pay each month for the premier account", "current-account-premier", ["£12"]),
    ("back in 2025 how much did you take for each cash withdrawal abroad on the everyday card", "fees-cards-2025", ["£2"]),
    ("what's the extra charge when I use a credit card in another country", "fees-cards", ["2.99%"]),
    ("do you charge for a banker's draft", "fees-current-accounts", ["Banker's draft", "£10"]),
    ("how much was a sepa payment to Europe in 2025", "fees-international-payments-2025", ["SEPA", "£3"]),
    ("how long does the exchange rate stay fixed on the screen when I send money abroad", "fees-international-payments", ["30 seconds"]),
    ("what's the early repayment on a personal loan when I've got under a year left", "fees-loans-and-mortgages", ["28 days' interest"]),
    ("what's the rate for a two year fixed mortgage if I've got a big deposit", "mortgage-fixed-rate", ["4.49%"]),
    ("I've signed the loan paperwork and changed my mind, how long do I have to back out", "personal-loan", ["14 days"]),
    ("What is the monthly fee for the Premier current account?", "current-account-premier", ["£12"]),
    ("What is the Premier current account fee per month?", "current-account-premier", ["£12"]),
    ("How much does the Premier current account cost each month?", "current-account-premier", ["£12"]),
    ("What does Premier cost monthly?", "current-account-premier", ["£12"]),
    ("How much is a CHAPS payment on a Premier current account?", "fees-current-accounts", ["£25"]),
    ("How much of the arranged overdraft is interest-free on the Premier current account?", "fees-current-accounts", ["£250"]),
    ("What does the Premier current account charge for cash withdrawals abroad?", "current-account-premier", ["no fee"]),
]
FIXTURE_DOCS = sorted({d for _, d, _ in GOLD})


def collapsed(doc: str) -> str:
    return " ".join((DOCS / f"{doc}.md").read_text(encoding="utf-8").split("---\n", 2)[2].split())


def _whole(figure: str, text: str) -> bool:
    return re.search(re.escape(figure) + r"(?![\d,]*\d)", text) is not None   # "£25" is not inside "£250"


def _figure_cases():
    """Each figure question run against the fixture page that holds its answer. Skipped when the answer is on no seed page, on
    several, or on one that is not a fixture page: an answer found by its string alone on the wrong page tests nothing."""
    pages = {p.stem: collapsed(p.stem) for p in DOCS.glob("*.md") if p.stem != "README"}
    out = []
    for q in json.loads(FIGURE_QUESTIONS.read_text(encoding="utf-8")):
        docs = [d for d, text in pages.items() if all(_whole(e, text) for e in q["expect"])]
        if len(docs) == 1 and docs[0] in FIXTURE_DOCS:
            out.append(pytest.param(q["question"], docs[0], q["expect"], id=q["id"],
                                    marks=[pytest.mark.xfail(strict=True, reason=PARAPHRASE)] if q["id"] == "Q-a008" else []))
    return out


FIGURE_CASES = _figure_cases()


def _gold_params():
    return [pytest.param(q, d, e, id=f"{d}:{q[:40]}", marks=[pytest.mark.xfail(strict=True, reason=PARAPHRASE)] if d == "arranged-overdraft" else [])
            for q, d, e in GOLD]


@pytest.fixture(scope="module")
def count_tokens():
    try:
        return TokenCounter(model_dir()).count_tokens
    except FileNotFoundError:
        pytest.skip("tokenizer.json missing; run scripts/fetch_models.py")


def test_premier_keeps_the_fee_sentences_within_the_cap(count_tokens):
    text = collapsed("current-account-premier")
    out = trim_passage(text, "What is the monthly fee for the Premier Current account?", PASSAGE_TOKEN_CAP, count_tokens)
    assert count_tokens(text) > PASSAGE_TOKEN_CAP and count_tokens(out) <= PASSAGE_TOKEN_CAP
    assert "It costs £12 a month" in out and "The monthly fee is £12." in out


@pytest.mark.parametrize("question,doc,expect", _gold_params())
def test_the_gold_figure_survives(count_tokens, question, doc, expect):
    text = collapsed(doc)
    out = trim_passage(text, question, PASSAGE_TOKEN_CAP, count_tokens)
    assert count_tokens(text) > PASSAGE_TOKEN_CAP and count_tokens(out) <= PASSAGE_TOKEN_CAP
    assert all(e in out for e in expect)


def test_enough_figure_questions_have_a_fixture_page():
    assert len(FIGURE_CASES) >= 20   # a fixture or question edit that silently empties the check fails here


@pytest.mark.parametrize("question,doc,expect", FIGURE_CASES)
def test_a_figure_question_keeps_its_answer(count_tokens, question, doc, expect):
    assert all(e in trim_passage(collapsed(doc), question, PASSAGE_TOKEN_CAP, count_tokens) for e in expect)


SYNTHETIC = [
    ("The premier account is our best account. It has many features and a phone team. The monthly fee is £12. You can leave at any time.",
     "premier monthly fee"),
    ("Fees are listed below. | Fee | Amount | |---|---| | SWIFT payment | £20 | | SEPA payment | £0 | Fees can change with notice.", "swift fee"),
]


@pytest.mark.parametrize("text,question,cap", [*[(collapsed(d), q, PASSAGE_TOKEN_CAP) for q, d, _ in GOLD], *[(t, q, 12) for t, q in SYNTHETIC]])
def test_a_matching_figure_unit_is_never_dropped_for_one_without_a_figure(count_tokens, text, question, cap):
    """Every matching unit with a figure that the trim dropped would not fit beside the matching figure units it kept."""
    units = split_units(text.split("\n"), count_tokens, 10**9)
    asked = {w: trim._forms(w) for w in trim._words(question)}
    heads = {u.table: trim._words(u.text) for u in units if u.kind == "thead"}
    def matches(u):
        seen = set().union(*map(trim._forms, trim._words(u.text) | heads.get(u.table, set())))
        return any(f & seen for f in asked.values())
    out = trim_passage(text, question, cap, count_tokens)
    figured = [i for i, u in enumerate(units) if u.kind != "thead" and re.search(r"\d", u.text) and matches(u)]
    kept = [i for i in figured if units[i].text in out]
    for i in set(figured) - set(kept):
        assert count_tokens(render_units(units, sorted([*kept, i]))) > cap, units[i].text
