"""Calibration of the two memory thresholds (ADR 0100) with the real bge-small-en-v1.5, through the real Mem0 search path.
NEAR_DUP: 40 labelled pairs scored passage against passage (Mem0Store.near). Merging a duplicate refreshes it and merging a
contradiction writes the newer statement over the stale one, so both are safe; merging a distinct fact loses one. Measured
on 2026-11-26: duplicates 0.864-0.993, contradictions 0.665-0.993 (a word swap scores 0.993), distinct 0.430-0.743, hard
distinct pairs (debit vs credit card, petrol station vs supermarket) up to 0.887. RECALL_MIN: query against passage; the
relevant fact scored 0.816-0.826 for its question, unrelated facts 0.366-0.622."""
import pytest

from synapse.knowledge.embed import DEFAULT_DIR, BgeEmbedder
from synapse.memory.app import NEAR_DUP, RECALL_MIN
from synapse.memory.mem0_store import Mem0Store

pytestmark = pytest.mark.skipif(not (DEFAULT_DIR / "model.onnx").is_file(), reason="models/ missing: run scripts/fetch_models.py")

PAIRS = [  # (stored fact, new fact, label)
    ("Prefers email over phone calls", "Prefers email to phone calls", "dup"),
    ("Prefers to be contacted by email", "Prefers being contacted by email", "dup"),
    ("Lives in Leeds", "Lives in Leeds.", "dup"),
    ("Has a guide dog", "Has a guide dog called Max", "dup"),
    ("Is hard of hearing and needs the agent to speak slowly", "Is hard of hearing; needs the agent to speak slowly", "dup"),
    ("Travels to Spain often for work", "Often travels to Spain for work", "dup"),
    ("Wants a replacement debit card sent to the branch", "Wants the replacement debit card sent to the branch", "dup"),
    ("Is waiting for a refund on a disputed payment", "Is still waiting for a refund on a disputed payment", "dup"),
    ("Asked about a personal loan for a car", "Asked about a personal loan to buy a car", "dup"),
    ("Prefers calls in the morning", "Prefers to be called in the morning", "dup"),
    ("Speaks Polish as a first language", "Speaks Polish as their first language", "dup"),
    ("Runs a small bakery business", "Runs a small bakery", "dup"),
    ("Recently moved house", "Has recently moved house", "dup"),
    ("Card was lost abroad on holiday", "Lost the card abroad while on holiday", "dup"),
    ("Prefers email over phone calls", "Prefers phone calls over email", "contradiction"),
    ("Lives in Leeds", "Lives in Manchester", "contradiction"),
    ("Prefers calls in the morning", "Prefers calls in the evening", "contradiction"),
    ("Wants paper statements", "Wants online statements only", "contradiction"),
    ("Is happy with the current overdraft limit", "Wants a higher overdraft limit", "contradiction"),
    ("Speaks Polish as a first language", "Speaks Spanish as a first language", "contradiction"),
    ("Wants the replacement card sent to the branch", "Wants the replacement card sent to their home address", "contradiction"),
    ("Is waiting for a refund on a disputed payment", "Has received the refund on the disputed payment", "contradiction"),
    ("Has a joint account with their partner", "Has closed the joint account with their partner", "contradiction"),
    ("Prefers text message alerts", "Does not want text message alerts", "contradiction"),
    ("Works night shifts", "Works day shifts", "contradiction"),
    ("Travels to Spain often for work", "No longer travels for work", "contradiction"),
    ("Prefers to speak to a person, not the assistant", "Is happy to use the assistant", "contradiction"),
    ("Prefers email over phone calls", "Lives in Leeds", "distinct"),
    ("Has a guide dog", "Is hard of hearing", "distinct"),
    ("Travels to Spain often for work", "Runs a small bakery business", "distinct"),
    ("Wants a replacement debit card", "Asked about a personal loan for a car", "distinct"),
    ("Prefers calls in the morning", "Prefers email for statements", "distinct"),
    ("Is waiting for a refund on a disputed payment", "Card was lost abroad on holiday", "distinct"),
    ("Speaks Polish as a first language", "Has a joint account with their partner", "distinct"),
    ("Recently moved house", "Wants a higher overdraft limit", "distinct"),
    ("Works night shifts", "Prefers calls in the evening", "distinct"),
    ("Has two children at university", "Pays university fees each term", "distinct"),
    ("Saving for a house deposit", "Asked about mortgage rates", "distinct"),
    ("Uses the mobile app daily", "Does not like the mobile app login", "distinct"),
    ("Card was declined at a petrol station", "Card was lost abroad on holiday", "distinct"),
]
HARD_DISTINCT = [("Has a guide dog", "Has a pet cat"), ("Has a credit card with us", "Has a mortgage with us"),
                 ("Prefers email for statements", "Prefers email for marketing offers"), ("Lost a debit card", "Lost a credit card"),
                 ("Lives with their mother", "Cares for their mother"),
                 ("Card was declined at a petrol station", "Card was declined at a supermarket")]
FACTS = ["Prefers email over phone calls", "Lives in Leeds", "Has a guide dog", "Card was lost abroad on holiday",
         "Is waiting for a refund on a disputed payment", "Asked about a personal loan for a car", "Is hard of hearing",
         "Runs a small bakery business"]
QUERIES = {"lost card Caller lost a card abroad and froze it": 3, "dispute refund still not arrived": 4,
           "loan enquiry for a new car": 5}


@pytest.fixture(scope="module")
def bge():
    return BgeEmbedder(DEFAULT_DIR)


def near_score(tmp_path, bge, a, b) -> float:
    s = Mem0Store(tmp_path, bge)
    try:
        s.add("C1001", a, "e", "strong_verified")
        return s.near("C1001", b, 0.0)["score"]
    finally:
        s.close()


def test_thresholds_calibrated(tmp_path, bge):
    scored = [(near_score(tmp_path / str(i), bge, a, b), label) for i, (a, b, label) in enumerate(PAIRS)]
    merged = [label for score, label in scored if score >= NEAR_DUP]
    assert len(PAIRS) == 40 and "distinct" not in merged  # a merge never loses a distinct fact
    # the spec's "precision on dup" is 12/13 (0.92) here, signed off by the owner on 2026-11-27: the one contradiction that
    # merges is a word swap, and the update writes the newer statement, which is what a contradiction should get
    assert sum(label == "dup" for label in merged) >= 10 and merged.count("contradiction") <= 1  # 12 of 14 dups, 1 contradiction
    hard = [near_score(tmp_path / f"h{i}", bge, a, b) for i, (a, b) in enumerate(HARD_DISTINCT)]
    assert max(hard) < NEAR_DUP - 0.05  # margin under the threshold


def test_identical_text_is_a_near_duplicate_on_the_passage_path(tmp_path, bge):
    assert near_score(tmp_path, bge, "Prefers email", "Prefers email") == pytest.approx(1.0, abs=1e-3)


def test_recall_ranks_the_relevant_fact_first_and_the_floor_keeps_every_fact(tmp_path, bge):
    s = Mem0Store(tmp_path, bge)
    try:
        for f in FACTS:
            s.add("C1001", f, "e", "strong_verified")
        for q, want in QUERIES.items():
            hits = s.search("C1001", q, top_k=10, threshold=RECALL_MIN)
            assert hits[0]["text"] == FACTS[want] and len(hits) == len(FACTS), q
    finally:
        s.close()
