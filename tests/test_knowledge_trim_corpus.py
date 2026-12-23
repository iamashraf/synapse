"""The production trim (production cap, production tokenizer) keeps the answer on the real sample-bank pages."""
from pathlib import Path

import pytest

from synapse.knowledge.trim import PASSAGE_TOKEN_CAP, trim_passage
from synapse.memory.embed import TokenCounter, model_dir

DOCS = Path(__file__).resolve().parent.parent / "seed" / "sample-bank" / "knowledge" / "docs"

CASES = [
    ("How old do I have to be to open a current account?", "current-account-everyday", "18 or older"),
    ("How old do I have to be to open a current account?", "eligibility-age-by-product", "Everyday Current Account | 18"),
    ("How many airport lounge visits do I get?", "current-account-premier", "6 visits"),
    ("How much does a SWIFT payment cost?", "fees-international-payments", "£20"),
    ("What is the minimum balance for the everyday account?", "current-account-everyday", "no minimum opening balance"),
    ("What are the overdraft limits?", "arranged-overdraft", "£100 to £5,000"),
    ("How much is a replacement card?", "fees-cards", "urgent delivery by the next working day within the UK | £15"),
]


@pytest.fixture(scope="module")
def count_tokens():
    try:
        return TokenCounter(model_dir()).count_tokens
    except FileNotFoundError:
        pytest.skip("tokenizer.json missing; run scripts/fetch_models.py")


@pytest.mark.parametrize("question,doc,keep", CASES, ids=[f"{d}:{k}" for _, d, k in CASES])
def test_the_answer_sentence_survives_the_production_trim(count_tokens, question, doc, keep):
    body = (DOCS / f"{doc}.md").read_text(encoding="utf-8").split("---\n", 2)[2]
    assert count_tokens(body) > PASSAGE_TOKEN_CAP   # else nothing is trimmed and the case proves nothing
    assert keep in trim_passage(body, question, PASSAGE_TOKEN_CAP, count_tokens)
