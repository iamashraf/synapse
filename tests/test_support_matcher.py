"""The support matcher: which shown passages back a sentence the model wrote. The real-model test pins the measured floors
(scripts/measure_support.py); the others use the word-bag embedder."""
import json
from pathlib import Path

import pytest
from support_fakes import BagEmbedder, DownEmbedder

from synapse.knowledge.embed import BgeEmbedder, TokenCounter, model_dir
from synapse.knowledge.passages import load_corpus
from synapse.knowledge.support import SupportMatcher, clauses, content_words

ROOT = Path(__file__).resolve().parent.parent
P1 = {"passage_id": "fees#1", "heading_path": "Fees > Abroad", "text": "A SWIFT payment costs £15 and arrives in 1 to 2 working days."}
P2 = {"passage_id": "cards#1", "heading_path": "Cards > Lost", "text": "Freeze a lost card in the app. A new card arrives in 3 to 5 working days."}


def bag():
    return SupportMatcher(BagEmbedder(), min_cosine=0.5, min_overlap=0.5, min_tail_cosine=0.3)


def test_a_sentence_matches_the_passage_that_says_it_and_not_the_other():
    assert bag().match("A SWIFT payment costs £15.", [P1, P2]) == [P1]
    assert bag().match("You can freeze a lost card in the app.", [P1, P2]) == [P2]


def test_a_claim_no_passage_makes_matches_nothing():
    assert bag().match("We also waive all fees for students.", [P1, P2]) == []


def test_a_passage_must_share_the_content_words_not_only_the_meaning():
    m = SupportMatcher(BagEmbedder(), min_cosine=0.0, min_overlap=0.5)
    assert m.match("Students pay nothing on mortgages.", [P1]) == []


def test_a_supported_head_does_not_carry_an_invented_tail():
    swift = {"passage_id": "fees#2", "heading_path": "International payment fees", "text": "A SWIFT payment costs £15."}
    m = bag()
    assert m.match("A SWIFT payment costs £15.", [swift]) == [swift]
    assert m.match("A SWIFT payment costs £15, and every other fee is waived for students.", [swift]) == []


def test_a_multi_clause_sentence_is_supported_when_every_clause_is_and_maps_to_each_passage():
    assert bag().match("A SWIFT payment costs £15, and you can freeze a lost card in the app.", [P1, P2]) == [P1, P2]
    assert bag().match("A SWIFT payment costs £15 and arrives in 1 to 2 working days.", [P1, P2])[0] == P1


def test_clauses_split_at_commas_and_conjunctions_and_a_short_fragment_joins_its_neighbour():
    assert clauses("The card fee is waived for students, but premier customers pay nothing.") == [
        "The card fee is waived for students", "but premier customers pay nothing."]
    assert clauses("We offer loans, cards or savings accounts.") == ["We offer loans cards savings accounts."]
    assert clauses("Open on Saturdays.") == ["Open on Saturdays."]


def test_the_embedder_failing_matches_nothing():
    assert SupportMatcher(DownEmbedder()).match("A SWIFT payment costs £15.", [P1]) == []


def test_content_words_drop_stopwords_and_plurals():
    assert content_words("The cards are in the apps") == {"card", "app"}


@pytest.mark.needs_models
def test_the_measured_floors_on_the_real_model():
    """41 supported sentences (30 paraphrases, 11 multi-clause), 31 prose claims no passage makes, 11 of them a supported head
    with an invented tail (wrong-figure cases are the figures check's)."""
    cases = json.loads((ROOT / "tests/fixtures/support_cases.json").read_text())
    corpus = {p.passage_id: {"passage_id": p.passage_id, "heading_path": p.heading_path, "text": p.text}
              for p in load_corpus(ROOT / "seed/sample-bank/knowledge/docs", TokenCounter(model_dir()).count_tokens)}
    m = SupportMatcher(BgeEmbedder(model_dir()))
    hit = {c["sentence"]: bool(m.match(c["sentence"], [corpus[i] for i in c["shown"]])) for c in cases}
    supported = [c["sentence"] for c in cases if c["supported"]]
    prose = [c["sentence"] for c in cases if not c["supported"] and (c.get("mixed") or not any(ch.isdigit() for ch in c["sentence"]))]
    assert sum(not hit[s] for s in supported) <= 5 and not [s for s in prose if hit[s]]
