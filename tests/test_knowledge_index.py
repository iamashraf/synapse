import re

import pytest

from knowledge_fakes import FakeEmbedder, count_words, fake_passages, last_sentence, passage_digest, shared_tail, write
from synapse.knowledge.index import TIER_AUDIENCES, Index, rrf
from synapse.knowledge.passages import load_corpus
from test_knowledge_corpus import DOCS, answerable
from test_knowledge_corpus import load as questions

DIGEST_8A = "7b14e485b4fdee086650436d21caf15d8499307400d9b5c571b2b1d9beb4872c"
SECRET = "loyalty rate of 4.9 percent for existing customers"


@pytest.fixture
def index(tmp_path):
    write(tmp_path, "fees-x", "public", "# Fees\nIntro line.\n## Abroad\nA SWIFT payment costs £15.\n### Euro\nSEPA is free.")
    write(tmp_path, "savings-x", "public", "# Savings\n## Rates\nOur savings rate for new customers is 3 percent.")
    write(tmp_path, "offers-x", "verified", f"# Loyalty offers\n## Loans\nWe offer a {SECRET} on loans.")
    write(tmp_path, "cards-x", "public", "# Cards\n## Lost\nFreeze a lost card in the app at once.")
    return Index.build(load_corpus(tmp_path, count_words))


def sentences(text: str) -> set[str]:
    return set(re.split(r"(?<=[.!?])\s+", text.strip()))


def test_passages_follow_headings(tmp_path):
    write(tmp_path, "fees-x", "public", "# Fees\nIntro line.\n## Abroad\nA SWIFT payment costs £15.\n### Euro\nSEPA is free.")
    ps = load_corpus(tmp_path, count_words)
    assert [p.heading_path for p in ps] == ["Fees", "Fees > Abroad", "Fees > Abroad > Euro"]
    assert [p.passage_id for p in ps] == ["fees-x#0", "fees-x#1", "fees-x#2"]
    assert {(p.doc_id, p.document, p.audience) for p in ps} == {("fees-x", "Fees", "public")}
    assert ps[1].text == "A SWIFT payment costs £15."


def test_skipped_level_extends_path_and_empty_sections_are_dropped(tmp_path):
    write(tmp_path, "d", "public", "# T\n## A\n#### Deep\nDeep text.\n## B\n### B1\nB1 text.")
    assert [p.heading_path for p in load_corpus(tmp_path, count_words)] == ["T > A > Deep", "T > B > B1"]


def test_size_and_overlap(tmp_path):
    text = " ".join(f"Sentence number {i} is here." for i in range(200))
    write(tmp_path, "long", "public", f"# T\n## S\n{text}")
    ps = load_corpus(tmp_path, count_words, max_tokens=320, overlap=60)
    assert len(ps) > 1 and all(count_words(p.text) <= 320 for p in ps)
    for a, b in zip(ps, ps[1:]):
        assert last_sentence(a.text) in b.text                   # the tail of a opens b
        assert 0 < count_words(shared_tail(a.text, b.text)) <= 60
    assert set().union(*(sentences(p.text) for p in ps)) == sentences(text)


def test_overlap_stops_at_section_boundary(tmp_path):
    a = " ".join(f"Alpha {i} is a sentence." for i in range(100))
    b = " ".join(f"Beta {i} is a sentence." for i in range(100))
    write(tmp_path, "two", "public", f"# T\n## A\n{a}\n## B\n{b}")
    ps = load_corpus(tmp_path, count_words, max_tokens=100, overlap=30)
    first_b = next(p for p in ps if p.heading_path == "T > B")
    assert not sentences(first_b.text) & sentences(a)
    assert first_b.text.startswith("Beta 0 is")


def test_table_rows_keep_header(tmp_path):
    header, sep = "| Item | Price |", "|---|---|"
    rows = [f"| item {i} | £{i} |" for i in range(100)]
    write(tmp_path, "table", "public", "# T\n## Prices\n" + "\n".join([header, sep, *rows]))
    ps = load_corpus(tmp_path, count_words, max_tokens=120, overlap=20)
    assert len(ps) > 1 and all(count_words(p.text) <= 120 for p in ps)
    assert all(p.text.startswith(f"{header}\n{sep}\n| item ") for p in ps)
    assert set(rows) == {line for p in ps for line in p.text.split("\n")[2:]}


def test_long_sentence_split_on_word_boundaries(tmp_path):
    words = [f"w{i}" for i in range(700)]
    write(tmp_path, "run", "public", "# T\n## S\n" + " ".join(words) + ".")
    ps = load_corpus(tmp_path, count_words, max_tokens=320, overlap=60)
    assert len(ps) >= 3 and all(count_words(p.text) <= 320 for p in ps)
    assert set(" ".join(p.text for p in ps).rstrip(".").split()) == set(words)


def test_numbered_list_items_stay_whole(tmp_path):
    write(tmp_path, "steps", "public", "# T\n## Steps\n1. Open the app. Choose Register.\n2. Enter the code.")
    assert load_corpus(tmp_path, count_words)[0].text == "1. Open the app. Choose Register.\n2. Enter the code."


@pytest.mark.parametrize("bad", ["---\naudience: public\neffective_date: 2026-01-01\n---\n# T\n## S\nx",
                                 "---\naudience: public\napproved_by: compliance\n---\n# T\n## S\nx",
                                 "---\naudience: public\napproved_by: compliance\neffective_date: 2026-13-01\n---\n# T\n## S\nx",
                                 "---\naudience: public\napproved_by: Bad Name!\neffective_date: 2026-01-01\n---\n# T\n## S\nx"])
def test_unapproved_document_refused(tmp_path, bad):
    (tmp_path / "doc.md").write_text(bad)
    with pytest.raises(ValueError, match="doc.md"):
        load_corpus(tmp_path, count_words)


def test_passages_carry_effective_date_and_approver():
    ps = load_corpus(DOCS, count_words)
    old = [p for p in ps if p.doc_id == "fees-cards-2025"]
    assert old and all(p.effective_date == "2025-01-01" and p.superseded_by == "fees-cards" for p in old)
    assert all(p.approved_by and p.effective_date for p in ps)


def test_front_matter_change_leaves_passage_text_unchanged():
    # id and text hash of the 8a corpus, recorded before the approval keys were added to the documents
    assert passage_digest(load_corpus(DOCS, count_words)) == DIGEST_8A


OK = "approved_by: compliance\neffective_date: 2026-01-01\n"
@pytest.mark.parametrize("bad", ["# T\n## S\nx", f"---\naudience: staff\n{OK}---\n# T", f"---\naudience: public\ncolour: red\n{OK}---\n# T",
                                 f"---\naudience: public\n{OK}---\n## No title", f"---\naudience: public\nsuperseded_by: nope\n{OK}---\n# T",
                                 f"---\naudience: public\n{OK}---\n# T\n# Second title", "---\n---\n# T"])
def test_malformed_document_names_file(tmp_path, bad):
    write(tmp_path, "good", "public", "# Good\n## S\nFine.")
    (tmp_path / "broken.md").write_text(bad)
    with pytest.raises(ValueError, match="broken.md"):
        load_corpus(tmp_path, count_words)


@pytest.mark.parametrize("make", ["empty", "missing", "readme_only"])
def test_no_documents_is_an_error(tmp_path, make):
    root = tmp_path / "docs"
    if make != "missing":
        root.mkdir()
    if make == "readme_only":
        (root / "README.md").write_text("fictional\ncoincidental\n")
    with pytest.raises(ValueError, match="no documents"):
        load_corpus(root, count_words)


def test_passages_carry_superseded_by(tmp_path):
    write(tmp_path, "fees", "public", "# Fees\n## A\nNow £2.")
    (tmp_path / "fees-old.md").write_text("---\naudience: public\nsuperseded_by: fees\napproved_by: compliance\neffective_date: 2026-01-01\n---\n# Fees (old, superseded)\n## A\nWas £3.")
    by_doc = {p.doc_id: p.superseded_by for p in load_corpus(tmp_path, count_words)}
    assert by_doc == {"fees": None, "fees-old": "fees"}


def test_real_corpus_superseded_editions():
    old = {p.doc_id: p.superseded_by for p in load_corpus(DOCS, count_words) if p.superseded_by}
    assert old == {"fees-cards-2025": "fees-cards", "fees-international-payments-2025": "fees-international-payments"}


def test_real_corpus_labels_resolve():
    ps = load_corpus(DOCS, count_words)
    for q in answerable(questions()):   # every weak label has a passage, so no question is silently unlabelled
        assert any(p.doc_id in q["docs"] and all(s.lower() in p.text.lower() for s in q["must_contain"]) for p in ps), q["id"]


def test_real_corpus_ids_are_stable():
    first, second = load_corpus(DOCS, count_words), load_corpus(DOCS, count_words)
    assert [p.passage_id for p in first] == [p.passage_id for p in second]
    assert len({p.passage_id for p in first}) == len(first)


def test_keyword_ranks_and_filters(index):
    hits = index.keyword("how much is a SWIFT payment", "unverified")
    assert hits[0][0].doc_id == "fees-x" and hits[0][1] > 0
    assert len(index) == 6   # fees-x has three sections, the others one each


def test_audience_filter_before_ranking(index):
    assert all(p.audience == "public" for p, _ in index.keyword(SECRET, "unverified"))
    assert index.keyword(SECRET, "unverified")       # public passages still match, so the filter is not just "no results"
    assert index.keyword(SECRET, "verified")[0][0].audience == "verified"


def test_keyword_limit(index):
    assert len(index.keyword("fees savings loyalty cards", "verified", n=2)) == 2


def test_unknown_tier_raises(index):
    with pytest.raises(ValueError):
        index.keyword("fees", "admin")
    assert set(TIER_AUDIENCES) == {"unverified", "verified"}


@pytest.mark.parametrize("q", ['"', "*", "NEAR(a b)", "fees AND", "-fees", "fees OR", "💳 fees", "¿", "a) b(",
                               'fees" OR "x', "fees*", "body:fees", "^fees", "{body}: x", "x" * 300, "_"])
def test_fts_syntax_is_plain_text(index, q):
    index.keyword(q, "unverified")    # no sqlite3.OperationalError


def test_operator_words_are_searched_as_words(index):
    assert index.keyword("NEAR AND fees", "unverified")[0][0].doc_id == "fees-x"


@pytest.fixture
def fake_index(tmp_path):
    write(tmp_path, "fees-x", "public", "# Fees\n## Abroad\nA SWIFT payment costs £15.")
    write(tmp_path, "savings-x", "public", "# Savings\n## Rates\nOur savings rate for new customers is 3 percent.")
    write(tmp_path, "offers-x", "verified", f"# Loyalty offers\n## Loans\nWe offer a {SECRET} on loans.")
    return Index.build(load_corpus(tmp_path, count_words), FakeEmbedder())


@pytest.fixture
def keyword_only_index(tmp_path):
    write(tmp_path, "fees-x", "public", "# Fees\n## Abroad\nA SWIFT payment costs £15.")
    return Index.build(load_corpus(tmp_path, count_words))


def test_rrf_order():
    a, b, c = fake_passages(3)
    assert [p for p, _ in rrf([[(a, 9), (b, 5)], [(b, .9), (c, .8)]])] == [b, a, c]
    assert rrf([[(a, 9)], [(a, .9)]])[0][1] == pytest.approx(2 / 61)
    assert rrf([[(a, 9)], []], k=10)[0][1] == pytest.approx(1 / 11)


def test_vector_respects_audience(fake_index):
    assert all(p.audience == "public" for p, _ in fake_index.vector("loyalty rate existing customers", "unverified"))
    assert fake_index.vector(SECRET, "verified")[0][0].audience == "verified"


def test_vector_scores_are_cosine_descending(fake_index):
    hits = fake_index.vector("SWIFT payment", "verified")
    assert hits[0][0].doc_id == "fees-x" and hits[0][1] <= 1.0 + 1e-6
    assert [s for _, s in hits] == sorted((s for _, s in hits), reverse=True)
    assert len(fake_index.vector("SWIFT payment", "verified", n=1)) == 1


def test_fused_combines_both_lists(fake_index):
    hits = fake_index.fused("SWIFT payment", "unverified")
    assert hits[0][0].doc_id == "fees-x" and all(p.audience == "public" for p, _ in hits)
    with pytest.raises(ValueError):
        fake_index.fused("x", "admin")


def test_vectors_round_trip_through_sqlite(fake_index):
    with fake_index._lock:
        rows = fake_index._db.execute("SELECT count(*), sum(length(v)) FROM vec").fetchone()
    assert rows == (3, 3 * 64 * 4)


def test_vector_without_embedder_raises(keyword_only_index):
    with pytest.raises(RuntimeError):
        keyword_only_index.vector("x", "unverified")
    with pytest.raises(RuntimeError):
        keyword_only_index.fused("x", "unverified")


def test_nothing_searchable_returns_empty(index):
    assert index.keyword("?? !!", "unverified") == [] and index.keyword("what is the", "unverified") == []
