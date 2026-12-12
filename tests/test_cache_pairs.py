"""The wrong-hit measurement: the guard keeps figure, negation and name mutations out, and a hit on another answer is counted."""
from knowledge_fakes import FakeEmbedder

from synapse.evals.answer_set import Question
from synapse.evals.cache_pairs import measure


def q(n, kind, text, docs=("fees",), must=("five pounds",)):
    return Question(id=f"a{n:03d}", split="tune", kind=kind, question=text, docs=list(docs), must_contain=list(must))


EMBED = lambda texts: FakeEmbedder().embed(texts, query=True)   # noqa: E731
SET = [q(1, "basic", "what does a lost card replacement cost"), q(2, "basic", "how much is a lost card replacement"),
       q(3, "basic", "what does a lost card replacement cost me", docs=("cards",), must=("free",)),
       q(4, "near_miss", "what does a lost card replacement cost abroad", docs=(), must=()),
       q(5, "basic", "how old must i be to open an account of 18 or more", docs=("age",), must=("18",))]


def test_mutations_never_hit_but_a_close_question_with_another_answer_does():
    got = measure(SET, EMBED, [0.9])["by_similarity"][0.9]
    assert got["wrong_hits"]["mutation"] == 0   # the guard refuses every added figure, negation and name
    assert got["wrong_hits"]["neighbour"] > 0   # q3 reads like q1 with another answer: only a human or the model can tell, and it is counted


def test_counts_cover_the_stored_questions_only_and_paraphrases_are_found():
    got = measure(SET, EMBED, [0.9])
    assert got["stored"] == 3   # a digit in the question keeps q5 out; the near miss is never stored
    assert got["negatives"] == (3 + 3 + 4) + 3 * 3 and got["paraphrases"] == 2   # other-answer questions per stored one, 3 mutations each; q1 and q2 share an answer
    assert got["by_similarity"][0.9]["paraphrase_hits"] <= 2


def test_a_higher_similarity_never_adds_wrong_hits():
    by = measure(SET, EMBED, [0.9, 0.99])["by_similarity"]
    assert sum(by[0.99]["wrong_hits"].values()) <= sum(by[0.9]["wrong_hits"].values())
